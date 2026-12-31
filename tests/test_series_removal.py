"""Owner-approved removal of retired or empty backup series (contract 1.7)."""
import os
import subprocess
from dataclasses import replace

import pytest

from home_services.config import RetiredSeries
from home_services.services import build_services
from home_services.worker import Stop, work_once


def rebuild(e, **backup_changes):
    config = replace(e.config, backup=replace(e.config.backup, **backup_changes))
    services = build_services(config, clock=e.clock)
    e.s.db.close()
    e.s = services
    return services


def series_named(client, headers, tag):
    return next(s for s in client.get("/api/v1/backups/series", headers=headers).json()["series"] if tag in s["tags"])


def test_active_series_cannot_be_removed(restic_env):
    client = restic_env.client()
    owner = restic_env.token("backups:read", "backups:manage")
    series = series_named(client, owner, "mac-workspace")
    assert series["removal"]["state"] == "unavailable"
    r = client.post(f"/api/v1/backups/series/{series['id']}/removal", headers={**owner, "Idempotency-Key": "k1"},
                    json={"confirm_snapshot_count": series["snapshot_count"]})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "series_not_removable"


def test_retired_primary_series_is_forgotten_and_pruned_by_the_worker(restic_env):
    rebuild(restic_env, retired_series=(RetiredSeries(host="fixture-mac", tag="mac-workspace", reason="replaced"),))
    client = restic_env.client()
    reader = restic_env.token("backups:read")
    owner = restic_env.token("backups:read", "backups:manage")
    series = series_named(client, owner, "mac-workspace")
    assert series["removal"]["state"] == "available"
    assert series["removal"]["writer"] == "home-services"
    path = f"/api/v1/backups/series/{series['id']}/removal"

    assert client.post(path, headers={**reader, "Idempotency-Key": "k"}, json={"confirm_snapshot_count": 1}).status_code == 403
    stale = client.post(path, headers={**owner, "Idempotency-Key": "stale"}, json={"confirm_snapshot_count": series["snapshot_count"] + 1})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "series_changed"

    created = client.post(path, headers={**owner, "Idempotency-Key": "go"}, json={"confirm_snapshot_count": series["snapshot_count"]})
    assert created.status_code == 201, created.text
    job_id = created.json()["request"]["id"]
    assert series_named(client, owner, "mac-workspace")["pending_removal"]["id"] == job_id

    while work_once(restic_env.s, "backup", "test-backup-worker", Stop()):
        pass
    job = restic_env.s.jobs.get(job_id)
    assert job["state"] == "succeeded", job
    assert len(job["result"]["removed"]) == series["snapshot_count"]
    assert not any("mac-workspace" in s["tags"] for s in client.get("/api/v1/backups/series", headers=owner).json()["series"])
    assert restic_env.s.backups.lease() is None, "the writer lease is released"


def test_busy_repository_blocks_removal_instead_of_competing(restic_env):
    rebuild(restic_env, retired_series=(RetiredSeries(host="fixture-mac", tag="mac-workspace"),))
    client = restic_env.client()
    owner = restic_env.token("backups:read", "backups:manage")
    series = series_named(client, owner, "mac-workspace")
    job_id = client.post(f"/api/v1/backups/series/{series['id']}/removal", headers={**owner, "Idempotency-Key": "busy"},
                         json={"confirm_snapshot_count": series["snapshot_count"]}).json()["request"]["id"]
    now = restic_env.clock.now()
    restic_env.s.db.execute("INSERT INTO repository_leases (repository, holder_kind, holder_id, acquired_at, expires_at) VALUES (?,?,?,?,?)",
                            ("primary", "backup_run", "run_other", now, now + 900))
    work_once(restic_env.s, "backup", "test-backup-worker", Stop())
    assert restic_env.s.jobs.get(job_id)["state"] == "blocked"
    assert series_named(client, owner, "mac-workspace")["snapshot_count"] == series["snapshot_count"]


@pytest.fixture
def companion_env(restic_env):
    e = restic_env
    repo = e.mount / "companion-repo"
    password = e.root / "companion-password"
    password.write_text("separate-companion-fixture-password")
    password.chmod(0o600)
    source = e.root / "mac-projects"
    source.mkdir()
    (source / "old.txt").write_bytes(b"older projects-only backup\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("RESTIC_")}
    env.update(RESTIC_REPOSITORY=str(repo), RESTIC_PASSWORD_FILE=str(password))
    for args in (["init"], ["backup", str(source), "--tag", "job-mac-projects", "--host", "fixture-mac", "--json"]):
        subprocess.run([e.config.backup.restic_binary, *args], env=env, capture_output=True, check=True)
    volume = replace(e.config.volumes[0], roots={**e.config.volumes[0].roots, "companion_recovery": "companion-repo"})
    config = replace(e.config, volumes=(volume,), backup=replace(
        e.config.backup, companion_password_file=str(password),
        retired_series=(RetiredSeries(host="fixture-mac", tag="job-mac-projects", reason="replaced by mac-workspace"),)))
    services = build_services(config, clock=e.clock)
    original = e.s
    e.s = services
    yield e
    services.db.close()
    e.s = original


def test_companion_series_waits_for_the_companion_to_remove_it(companion_env):
    e = companion_env
    client = e.client()
    owner = e.token("backups:read", "backups:manage")
    companion = e.token("backups:report", "backups:read", "jobs:read")
    series = series_named(client, owner, "job-mac-projects")
    assert series["repository"] == "companion"
    assert series["removal"]["writer"] == "files-backups-companion"
    created = client.post(f"/api/v1/backups/series/{series['id']}/removal", headers={**owner, "Idempotency-Key": "c1"},
                          json={"confirm_snapshot_count": 1}).json()["request"]
    assert created["state"] == "waiting_for_writer"
    # Home Services itself never writes the companion's repository.
    assert not any(work_once(e.s, "backup", "w", Stop()) for _ in range(2))

    pending = client.get("/api/v1/backups/removal-requests", headers=companion, params={"repository": "companion"}).json()["requests"]
    assert [r["id"] for r in pending] == [created["id"]]
    bad = client.post(f"/api/v1/backups/removal-requests/{created['id']}/result", headers=companion,
                      json={"state": "succeeded", "removed": ["f" * 64]})
    assert bad.status_code == 409 and bad.json()["error"]["code"] == "snapshot_mismatch"
    done = client.post(f"/api/v1/backups/removal-requests/{created['id']}/result", headers=companion,
                       json={"state": "succeeded", "removed": created["snapshot_ids"]})
    assert done.status_code == 200 and done.json()["state"] == "succeeded"
    assert client.get("/api/v1/backups/removal-requests", headers=companion).json()["requests"] == []
