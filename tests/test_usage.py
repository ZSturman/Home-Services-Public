"""Storage usage by area and Files/Backups allocations (contract 1.7)."""
import hashlib

from home_services.usage import DEVICE_BACKUPS_DIR, area_for
from home_services.worker import Stop, schedule_maintenance, work_once


def upload(client, headers, path, data=b"x" * 100):
    r = client.post("/api/v1/transfers/uploads", headers=headers,
                    json={"path": path, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    if r.status_code != 201:
        return r
    upload_id = r.json()["id"]
    assert client.put(f"/api/v1/transfers/uploads/{upload_id}/content", headers={**headers, "Upload-Offset": "0"},
                      content=data).status_code == 200
    return client.post(f"/api/v1/transfers/uploads/{upload_id}/complete", headers=headers, json={})


def test_area_for_separates_device_backups():
    assert area_for("Documents/a.txt") == "files"
    assert area_for(f"{DEVICE_BACKUPS_DIR}/iPhone/Photos/2026/11/IMG_1.HEIC") == "backups"
    assert area_for(DEVICE_BACKUPS_DIR + "x/a") == "files"


def test_measure_reports_areas_owners_and_other_data(env):
    (env.files / "Documents").mkdir()
    (env.files / "Documents" / "a.bin").write_bytes(b"a" * 1000)
    (env.files / DEVICE_BACKUPS_DIR / "iPad").mkdir(parents=True)
    (env.files / DEVICE_BACKUPS_DIR / "iPad" / "p.heic").write_bytes(b"p" * 400)
    client = env.client()
    h = env.token("storage:read")

    before = client.get("/api/v1/storage/usage", headers=h).json()
    assert before["measured_at"] is None
    assert next(c for c in before["categories"] if c["id"] == "files")["used_bytes"] is None

    env.s.usage.measure()
    report = client.get("/api/v1/storage/usage", headers=h).json()
    by_id = {c["id"]: c for c in report["categories"]}
    assert by_id["files"]["used_bytes"] == 1000
    assert by_id["files"]["owner"] == "files-backups"
    assert {p["id"] for p in by_id["backups"]["parts"]} >= {"device_backups"}
    assert next(p for p in by_id["backups"]["parts"] if p["id"] == "device_backups")["used_bytes"] == 400
    assert by_id["recordings"]["owner"] == "camera-monitor"
    assert by_id["recordings"]["limit_bytes"] == env.config.limits.camera_quota_bytes
    assert "other" in by_id and by_id["other"]["policy"] == "unmanaged"
    assert report["allocations"]["files"]["limit_bytes"] is None


def roomy(env):
    """The fixture volume is this computer's disk, mostly data Home Services
    does not manage; pretend the disk has room for allocations."""
    env.s.usage.allocatable = lambda total=None: 10**12


def test_files_allocation_refuses_uploads_and_counts_trash_and_restore(env):
    roomy(env)
    client = env.client()
    writer = env.token("storage:read", "storage:write", "transfers:write")
    owner = env.token("storage:read", "storage:allocate")
    env.s.usage.measure()

    r = client.put("/api/v1/storage/allocations", headers=owner, json={"files_limit_bytes": 250, "backups_limit_bytes": None})
    assert r.status_code == 200, r.text
    assert r.json()["files"]["limit_bytes"] == 250

    assert upload(client, writer, "one.bin").status_code == 200
    assert upload(client, writer, "two.bin").status_code == 200
    refused = upload(client, writer, "three.bin")
    assert refused.status_code == 507
    assert refused.json()["error"]["code"] == "allocation_exceeded"
    assert refused.json()["error"]["details"]["allocation"] == "files"

    # Deleting (to Trash) frees the allocation; restoring uses it again.
    trashed = client.post("/api/v1/storage/files/trash", headers=writer, json={"path": "one.bin"}).json()
    assert upload(client, writer, "three.bin").status_code == 200
    assert client.post(f"/api/v1/storage/files/trash/{trashed['id']}/restore", headers=writer, json={}).status_code == 200
    assert env.s.usage.used()["files"] == 300

    # Device backups use the Backups allocation, not Files.
    (env.files / DEVICE_BACKUPS_DIR).mkdir()
    assert upload(client, writer, f"{DEVICE_BACKUPS_DIR}/photo.heic").status_code == 200
    assert env.s.usage.used()["device_backups"] == 100


def test_backups_allocation_refuses_phone_copies_when_full(env):
    roomy(env)
    client = env.client()
    writer = env.token("storage:read", "storage:write", "transfers:write")
    env.s.usage.measure()
    env.s.usage.set_allocations(None, 150, "test")
    (env.files / DEVICE_BACKUPS_DIR).mkdir()
    assert upload(client, writer, f"{DEVICE_BACKUPS_DIR}/a.heic").status_code == 200
    refused = upload(client, writer, f"{DEVICE_BACKUPS_DIR}/b.heic")
    assert refused.status_code == 507
    assert refused.json()["error"]["details"]["allocation"] == "backups"
    # Ordinary files are unaffected by the Backups limit.
    assert upload(client, writer, "Documents.bin").status_code == 200


def test_allocations_need_scope_and_fit_the_disk(env):
    client = env.client()
    reader = env.token("storage:read", "storage:write")
    r = client.put("/api/v1/storage/allocations", headers=reader, json={"files_limit_bytes": 1, "backups_limit_bytes": None})
    assert r.status_code == 403
    assert r.json()["error"]["details"]["required_scope"] == "storage:allocate"
    owner = env.token("storage:read", "storage:allocate")
    env.s.usage.measure()
    too_much = env.s.usage.allocatable() + 1
    r = client.put("/api/v1/storage/allocations", headers=owner, json={"files_limit_bytes": too_much, "backups_limit_bytes": None})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "allocation_exceeds_available"


def test_backup_allocation_is_readable_by_the_companion(env):
    roomy(env)
    client = env.client()
    companion = env.token("backups:report", "backups:read", "jobs:read")
    env.s.usage.measure()
    env.s.usage.set_allocations(None, 5_000_000, "test")
    body = client.get("/api/v1/backups/allocation", headers=companion).json()
    assert body["limit_bytes"] == 5_000_000
    assert body["policy"] == "delete_oldest"
    assert {r["id"] for r in body["repositories"]} == {"companion", "primary", "device_backups"}


def test_storage_worker_schedules_measurement_when_stale(env):
    schedule_maintenance(env.s)
    assert any(job["kind"] == "storage.usage" for job in env.s.jobs.list())
    while work_once(env.s, "storage", "test-worker", Stop()):
        pass
    assert env.s.usage.sample() is not None
    assert not env.s.usage.sample_is_stale()
    # A fresh sample is not measured again within the interval.
    before = len(env.s.jobs.list())
    env.clock.advance(3600)
    schedule_maintenance(env.s)
    assert sum(1 for job in env.s.jobs.list() if job["kind"] == "storage.usage") == 1
    assert len(env.s.jobs.list()) == before + 1  # only the hourly cleanup
