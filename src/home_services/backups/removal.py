"""Owner-approved removal of old backup series (contract 1.7).

A series is one (repository, host, paths, tags) history. Only series nothing
writes any more can be removed: ones the operator marked retired, or whose
newest snapshot is empty. The request names the exact snapshot count the
owner saw; if the series changed since, it is refused.

Each repository's writer performs the removal:

- **primary** (the repository Home Services reads and maintains): a
  `backup.remove_series` job in the backup worker forgets exactly the approved
  snapshot IDs under the repository writer lease, then prunes.
- **companion** (written by the Files & Backups Mac companion): Home Services
  records the request; the companion removes the snapshots after its next
  backup and reports the result. Home Services never writes that repository.
"""
from __future__ import annotations

import hashlib
import json

from ..db import Database
from ..errors import Conflict, NotFound, ServiceError
from ..runtime import Clock, IdFactory, iso
from .restic import snapshot_timestamp

REQUESTS_KEY = "backups.removal_requests"
COMPANION_WRITER = "files-backups-companion"
REMOVAL_LEASE_SECONDS = 12 * 3600


def series_key(snap: dict) -> tuple:
    return (snap.get("repository", "primary"), snap["hostname"], tuple(snap["paths"]), tuple(sorted(snap["tags"])))


def series_id(key: tuple) -> str:
    return "ser_" + hashlib.sha256(json.dumps(key).encode()).hexdigest()[:16]


class SeriesRemoval:
    def __init__(self, coordinator, jobs, db: Database, clock: Clock, ids: IdFactory):
        self.coordinator, self.jobs, self.db, self.clock, self.ids = coordinator, jobs, db, clock, ids

    # --- series -------------------------------------------------------------

    def _requests(self) -> list[dict]:
        raw = self.db.get_meta(REQUESTS_KEY)
        return json.loads(raw) if raw else []

    def _save(self, requests: list[dict]) -> None:
        self.db.set_meta(REQUESTS_KEY, json.dumps(requests[-200:]))

    def _grouped(self) -> dict[tuple, list[dict]]:
        grouped: dict[tuple, list[dict]] = {}
        for snap in self.coordinator.recovery.snapshots(max_age=60):
            grouped.setdefault(series_key(snap), []).append(snap)
        return grouped

    def _eligibility(self, newest: dict, has_source: bool) -> tuple[bool, str]:
        retired = self.coordinator._retired(newest)
        contents = newest.get("contents") or {}
        empty = contents.get("files") == 0
        if has_source and not retired:
            return False, "a registered backup still writes this series"
        if retired:
            return True, "retired: nothing writes this series any more"
        if empty:
            return True, "empty: its newest snapshot holds no files"
        return False, "only retired or empty series can be removed; active history is thinned by the Backups limit instead"

    def _source_for(self, key: tuple) -> str | None:
        """The registered source writing this series, if exactly one matches."""
        primary = key[0] == "primary"
        rows = self.db.all("SELECT id, tag, path, repository FROM backup_sources")
        matches = [r["id"] for r in rows if r["tag"] in key[3] and r["path"] in key[2] and (r["repository"] == "primary") == primary]
        return matches[0] if len(matches) == 1 else None

    def series(self) -> list[dict]:
        requests = self._requests()
        out = []
        for key, snaps in self._grouped().items():
            snaps.sort(key=lambda s: snapshot_timestamp(s["time"]))
            newest, oldest = snaps[-1], snaps[0]
            source = self._source_for(key)
            removable, reason = self._eligibility(newest, source is not None)
            sid = series_id(key)
            pending = next((r for r in reversed(requests) if r["series_id"] == sid and r["state"] in ("waiting_for_writer", "running")), None)
            out.append({
                "id": sid, "repository": key[0], "hostname": key[1], "paths": list(key[2]), "tags": list(key[3]),
                "snapshot_count": len(snaps), "oldest_at": oldest["time"], "newest_at": newest["time"],
                "newest_contents": newest.get("contents"), "source_id": source,
                "retired": self.coordinator._retired(newest),
                "removal": {"state": "available" if removable else "unavailable", "reason": reason,
                            "writer": COMPANION_WRITER if key[0] == "companion" else "home-services"},
                "pending_removal": pending or self._job_request(sid),
            })
        out.sort(key=lambda s: (s["repository"], s["newest_at"]))
        return out

    def _job_request(self, sid: str) -> dict | None:
        for job in self.jobs.list(kind="backup.remove_series", limit=20):
            if job["params"].get("series_id") == sid and job["state"] in ("waiting", "running", "blocked"):
                return {"id": job["id"], "state": job["state"], "kind": "job"}
        return None

    def _find(self, sid: str) -> tuple[tuple, list[dict]]:
        for key, snaps in self._grouped().items():
            if series_id(key) == sid:
                return key, sorted(snaps, key=lambda s: snapshot_timestamp(s["time"]))
        raise NotFound("backup series not found", code="series_not_found", details={"series_id": sid})

    # --- requests -----------------------------------------------------------

    def request(self, sid: str, *, confirm_snapshot_count: int, principal_id: str | None, idempotency_key: str) -> dict:
        key, snaps = self._find(sid)
        listing = next((s for s in self.series() if s["id"] == sid), None)
        if listing is None or listing["removal"]["state"] != "available":
            raise Conflict(listing["removal"]["reason"] if listing else "series not found", code="series_not_removable",
                           details={"series_id": sid})
        if confirm_snapshot_count != len(snaps):
            raise Conflict("the series changed since it was reviewed", code="series_changed",
                           details={"series_id": sid, "snapshot_count": len(snaps)})
        params = {"series_id": sid, "repository": key[0], "hostname": key[1], "paths": list(key[2]), "tags": list(key[3]),
                  "snapshot_ids": [s["id"] for s in snaps]}
        if key[0] == "primary":
            job, _ = self.jobs.create("backup.remove_series", params, idempotency_key=idempotency_key, created_by=principal_id)
            return {"request": {"id": job["id"], "kind": "job", "state": job["state"], **params}}
        requests = self._requests()
        existing = next((r for r in requests if r.get("idempotency_key") == idempotency_key), None)
        if existing is not None:
            return {"request": existing}
        entry = {"id": self.ids.new("rmv"), "kind": "writer_request", "state": "waiting_for_writer", "writer": COMPANION_WRITER,
                 "requested_at": iso(self.clock.now()), "requested_by": principal_id, "idempotency_key": idempotency_key,
                 "result": None, **params}
        requests.append(entry)
        self._save(requests)
        return {"request": entry}

    def pending(self, repository: str | None = None) -> list[dict]:
        return [r for r in self._requests() if r["state"] == "waiting_for_writer" and (repository is None or r["repository"] == repository)]

    def report(self, request_id: str, *, state: str, removed: list[str], error: str | None) -> dict:
        if state not in ("succeeded", "failed"):
            raise ServiceError("state must be succeeded or failed", code="invalid_state")
        requests = self._requests()
        entry = next((r for r in requests if r["id"] == request_id), None)
        if entry is None:
            raise NotFound("removal request not found")
        if entry["state"] != "waiting_for_writer":
            raise Conflict(f"request is {entry['state']}", code="request_not_waiting")
        unexpected = sorted(set(removed) - set(entry["snapshot_ids"]))
        if unexpected:
            raise Conflict("reported snapshots were not part of the approved request", code="snapshot_mismatch",
                           details={"unexpected": unexpected[:10]})
        entry.update(state=state, finished_at=iso(self.clock.now()), result={"removed": removed, "error": error})
        self._save(requests)
        return entry

    # --- primary repository (backup worker) ---------------------------------

    def acquire_lease(self, job_id: str) -> None:
        coordinator = self.coordinator
        coordinator.reap()
        now = self.clock.now()
        with self.db.tx():
            lease = self.db.one("SELECT * FROM repository_leases WHERE repository='primary'")
            if lease is not None:
                raise Conflict("another writer holds the repository lease", code="repository_busy",
                               details={"holder_kind": lease["holder_kind"], "expires_at": iso(lease["expires_at"])})
            self.db.execute("INSERT INTO repository_leases (repository, holder_kind, holder_id, acquired_at, expires_at) VALUES (?,?,?,?,?)",
                            ("primary", "series_removal", job_id, now, now + REMOVAL_LEASE_SECONDS))

    def release_lease(self, job_id: str) -> None:
        self.db.execute("DELETE FROM repository_leases WHERE repository='primary' AND holder_id=?", (job_id,))

    def approved_snapshots(self, params: dict) -> list[str]:
        """The approved IDs still present, re-checked against the series."""
        key, snaps = self._find(params["series_id"])
        listing = next((s for s in self.series() if s["id"] == params["series_id"]), None)
        if key[0] != "primary" or listing is None or listing["removal"]["state"] != "available":
            raise Conflict("the series is no longer removable", code="series_not_removable")
        present = {s["id"] for s in snaps}
        return [i for i in params["snapshot_ids"] if i in present]
