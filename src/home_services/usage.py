"""Storage usage by area and owner-set allocations (contract 1.7).

The storage worker measures each managed root's size periodically (walking
large repositories is slow on a USB disk, so the gateway never does it).
Between measurements, published uploads, Trash moves, restores, and moves
between areas adjust running deltas, so allocation checks stay current.

Two allocations exist, both optional (no limit until the owner sets one):

- **files**: ordinary files in the files root. Uploads that would exceed it
  are refused with `507 allocation_exceeded`.
- **backups**: every backup on the volume: the primary restic repository,
  the companion's repository, and phone/tablet copies under the files
  root's `Device Backups/` folder. Snapshot writers keep their repositories
  inside it by removing their own oldest snapshots (always keeping the newest
  of each source). Phone copies are not thinned; their uploads are refused
  when the allocation is full.

Nothing here deletes data.
"""
from __future__ import annotations

import json
import os
import stat
import threading
from pathlib import Path

from .config import Config
from .db import Database
from .errors import Conflict, InsufficientSpace, ServiceError
from .runtime import Clock, iso
from .volumes import VolumeGuard

DEVICE_BACKUPS_DIR = "Device Backups"
SAMPLE_KEY = "storage.usage_sample"
DELTAS_KEY = "storage.usage_deltas"
ALLOCATIONS_KEY = "storage.allocations"
MEASURE_INTERVAL_SECONDS = 6 * 3600
AREAS = ("files", "backups")
_lock = threading.Lock()


def tree_bytes(path: Path, should_stop=None) -> int:
    """Logical size of regular files below `path`. Symlinks are not followed."""
    total = 0
    stack = [path]
    while stack:
        if should_stop is not None and should_stop():
            raise InterruptedError("measurement stopped")
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(st.st_mode):
                        stack.append(Path(entry.path))
                    elif stat.S_ISREG(st.st_mode):
                        total += st.st_size
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            continue
    return total


def area_for(relative_path: str) -> str:
    """Which allocation a files-root path belongs to."""
    first = relative_path.strip("/").split("/", 1)[0]
    return "backups" if first == DEVICE_BACKUPS_DIR else "files"


class UsageTracker:
    def __init__(self, config: Config, db: Database, guard: VolumeGuard, clock: Clock):
        self.config, self.db, self.guard, self.clock = config, db, guard, clock

    # --- persisted state ----------------------------------------------------

    def _json(self, key: str, default):
        raw = self.db.get_meta(key)
        if raw is None:
            return default
        try:
            return json.loads(raw)
        except ValueError:
            return default

    def sample(self) -> dict | None:
        return self._json(SAMPLE_KEY, None)

    def deltas(self) -> dict:
        return {"files": 0, "device_backups": 0, **self._json(DELTAS_KEY, {})}

    def allocations(self) -> dict:
        return {"files_limit_bytes": None, "backups_limit_bytes": None, "updated_at": None, "updated_by": None,
                **self._json(ALLOCATIONS_KEY, {})}

    def sample_is_stale(self) -> bool:
        sample = self.sample()
        return sample is None or self.clock.now() - sample["measured_epoch"] >= MEASURE_INTERVAL_SECONDS

    def add(self, area: str, delta: int) -> None:
        """Adjusts an area between measurements (publish, Trash, restore, move)."""
        if delta == 0:
            return
        key = "files" if area == "files" else "device_backups"
        # BEGIN IMMEDIATE: atomic against the storage worker's measurement.
        with _lock, self.db.tx():
            deltas = self.deltas()
            deltas[key] = int(deltas[key]) + int(delta)
            self.db.set_meta(DELTAS_KEY, json.dumps(deltas))

    # --- measurement (storage worker only) ------------------------------------

    def _root(self, role: str) -> Path | None:
        if self.config.volume_for_role(role) is None:
            return None
        try:
            return self.guard.root_path(role, write=False)
        except ServiceError:
            return None

    def measure(self, should_stop=None) -> dict:
        """Walks every managed root (read-only) and records a new sample."""
        started = self.deltas()
        sizes: dict[str, int | None] = {}
        files_root = self.guard.root_path("files", write=False)
        device = tree_bytes(files_root / DEVICE_BACKUPS_DIR, should_stop)
        sizes["device_backups"] = device
        sizes["files"] = max(0, tree_bytes(files_root, should_stop) - device)
        staging = self._root("staging")
        trash = tree_bytes(staging / "trash", should_stop) if staging else None
        sizes["trash"] = trash
        sizes["upload_staging"] = max(0, tree_bytes(staging, should_stop) - (trash or 0)) if staging else None
        for role in ("recordings", "restic_repository", "companion_recovery", "legacy_media"):
            root = self._root(role)
            sizes[role] = tree_bytes(root, should_stop) if root else None
        now = self.clock.now()
        sample = {"measured_epoch": now, "measured_at": iso(now), "sizes": sizes}
        with _lock, self.db.tx():
            current = self.deltas()
            # Changes recorded while walking are already in the new sample or
            # will be counted by the next one; keep only those made since the start.
            remaining = {key: int(current[key]) - int(started[key]) for key in ("files", "device_backups")}
            self.db.set_meta(SAMPLE_KEY, json.dumps(sample))
            self.db.set_meta(DELTAS_KEY, json.dumps(remaining))
        return sample

    # --- current usage ----------------------------------------------------

    def _reserved(self, area: str) -> int:
        """Bytes still to arrive for open uploads into an area."""
        like = DEVICE_BACKUPS_DIR + "/%"
        op = "LIKE" if area == "backups" else "NOT LIKE"
        row = self.db.one(f"SELECT COALESCE(SUM(size - offset), 0) AS r FROM uploads WHERE state IN ('open','verifying') AND path {op} ?",
                          (like,))
        return int(row["r"])

    def used(self) -> dict:
        """Current bytes per allocation area (None until first measured)."""
        sample = self.sample()
        if sample is None:
            return {"files": None, "backups": None, "device_backups": None}
        sizes, deltas = sample["sizes"], self.deltas()
        files = max(0, (sizes.get("files") or 0) + deltas["files"])
        device = max(0, (sizes.get("device_backups") or 0) + deltas["device_backups"])
        repositories = sum(sizes.get(role) or 0 for role in ("restic_repository", "companion_recovery"))
        return {"files": files, "backups": device + repositories, "device_backups": device}

    def check(self, area: str, new_bytes: int) -> None:
        """Refuses data that would exceed the owner's allocation for `area`."""
        limit = self.allocations()[f"{area}_limit_bytes"]
        if limit is None:
            return
        used = self.used()[area]
        if used is None:
            return  # not measured yet: only free space applies
        reserved = self._reserved(area)
        if used + reserved + new_bytes > limit:
            raise InsufficientSpace(f"the {area} allocation is full", code="allocation_exceeded", details={
                "allocation": area, "limit_bytes": limit, "used_bytes": used, "reserved_bytes": reserved,
                "requested_bytes": new_bytes})

    # --- reports ------------------------------------------------------------

    def _capacity(self) -> tuple[str, int, int]:
        volume = self.config.volume_for_role("files")
        st, _ = self.guard.require(volume)
        return volume.id, st.total_bytes or 0, st.free_bytes or 0

    def allocatable(self, total: int | None = None) -> int | None:
        """Largest combined Files + Backups allocation: the disk minus the
        reserve, the camera quota, Trash, in-progress uploads, archived
        camera media, and data Home Services does not manage."""
        sample = self.sample()
        if total is None:
            _, total, free = self._capacity()
        else:
            free = None
        if sample is None:
            return max(0, total - self.config.limits.volume_reserve_bytes)
        sizes = sample["sizes"]
        if free is None:
            _, _, free = self._capacity()
        managed = sum(v or 0 for v in sizes.values())
        other = max(0, (total - free) - managed)
        recordings = max(sizes.get("recordings") or 0, self.config.limits.camera_quota_bytes)
        held = other + recordings + (sizes.get("trash") or 0) + (sizes.get("upload_staging") or 0) + (sizes.get("legacy_media") or 0)
        return max(0, total - self.config.limits.volume_reserve_bytes - held)

    def set_allocations(self, files_limit: int | None, backups_limit: int | None, principal: str | None) -> dict:
        for name, value in (("files_limit_bytes", files_limit), ("backups_limit_bytes", backups_limit)):
            if value is not None and value < 0:
                raise ServiceError(f"{name} must be zero or more, or null for no limit", code="invalid_allocation")
        most = self.allocatable()
        requested = (files_limit or 0) + (backups_limit or 0)
        if most is not None and requested > most:
            raise Conflict("Files and Backups together would exceed the space available for them", code="allocation_exceeds_available",
                           details={"allocatable_bytes": most, "requested_bytes": requested})
        value = {"files_limit_bytes": files_limit, "backups_limit_bytes": backups_limit,
                 "updated_at": iso(self.clock.now()), "updated_by": principal}
        self.db.set_meta(ALLOCATIONS_KEY, json.dumps(value))
        return self.allocations_view()

    def allocations_view(self) -> dict:
        allocations, used = self.allocations(), self.used()
        return {
            "files": {"limit_bytes": allocations["files_limit_bytes"], "used_bytes": used["files"], "policy": "reject_when_full"},
            "backups": {"limit_bytes": allocations["backups_limit_bytes"], "used_bytes": used["backups"], "policy": "delete_oldest",
                        "keep_latest_per_source": 1},
            "allocatable_bytes": self.allocatable(),
            "updated_at": allocations["updated_at"],
        }

    def report(self) -> dict:
        volume_id, total, free = self._capacity()
        sample = self.sample()
        sizes = (sample or {}).get("sizes", {})
        used, allocations = self.used(), self.allocations()
        limits = self.config.limits

        def category(cid, name, size, *, owner=None, limit=None, policy, detail=None, parts=None):
            entry = {"id": cid, "name": name, "owner": owner, "used_bytes": size, "limit_bytes": limit, "policy": policy, "detail": detail}
            if parts is not None:
                entry["parts"] = parts
            return entry

        backup_parts = []
        if self.config.volume_for_role("companion_recovery"):
            backup_parts.append(category("companion_repository", "Mac backups", sizes.get("companion_recovery"),
                                         owner="files-backups-companion", policy="delete_oldest",
                                         detail="Restic snapshots written by the Files & Backups Mac companion."))
        if self.config.volume_for_role("restic_repository"):
            backup_parts.append(category("primary_repository", "Pi backup repository", sizes.get("restic_repository"),
                                         owner="home-services", policy="unmanaged",
                                         detail="Older Mac snapshots and Pi service backups. Retired series can be reviewed in Backups."))
        backup_parts.append(category("device_backups", "Phone and tablet backups", used["device_backups"], owner="files-backups",
                                     policy="reject_when_full", detail=f"Copies in Files › {DEVICE_BACKUPS_DIR}; never thinned out."))
        categories = [
            category("files", "Files", used["files"], owner="files-backups", limit=allocations["files_limit_bytes"],
                     policy="reject_when_full", detail="Uploaded and managed through Files & Backups."),
            category("backups", "Backups", used["backups"], owner="files-backups", limit=allocations["backups_limit_bytes"],
                     policy="delete_oldest", detail="Oldest snapshots are removed to make room; the newest of each source is kept.",
                     parts=backup_parts),
            category("trash", "Trash", sizes.get("trash"), owner="files-backups", policy="expires",
                     detail=f"Deleted files, removed permanently after {limits.trash_retention_days} days."),
            category("upload_staging", "In-progress uploads and app mailboxes", sizes.get("upload_staging"), owner="home-services",
                     limit=limits.staging_cap_bytes, policy="reserved"),
        ]
        if self.config.volume_for_role("recordings"):
            categories.append(category("recordings", "Camera recordings", sizes.get("recordings"), owner="camera-monitor",
                                       limit=limits.camera_quota_bytes, policy="delete_oldest",
                                       detail="Recorded by Home Services for Camera Monitor; oldest unprotected footage expires first."))
        if self.config.volume_for_role("legacy_media"):
            categories.append(category("legacy_media", "Archived camera events", sizes.get("legacy_media"), owner="camera-monitor",
                                       policy="unmanaged", detail="Read-only media from the earlier camera setup."))
        if sample is not None:
            managed = sum(v or 0 for v in sizes.values())
            categories.append(category("other", "Other data on this disk", max(0, (total - free) - managed), policy="unmanaged",
                                       detail="Folders Home Services does not manage, such as personal archives."))
        return {
            "volume_id": volume_id, "total_bytes": total, "free_bytes": free,
            "volume_reserve_bytes": limits.volume_reserve_bytes,
            "measured_at": (sample or {}).get("measured_at"),
            "categories": categories,
            "allocations": {
                "files": {"limit_bytes": allocations["files_limit_bytes"], "used_bytes": used["files"], "policy": "reject_when_full"},
                "backups": {"limit_bytes": allocations["backups_limit_bytes"], "used_bytes": used["backups"], "policy": "delete_oldest"},
            },
            "allocatable_bytes": self.allocatable(total),
        }

    def backup_allocation(self) -> dict:
        """What a snapshot writer needs to keep its repository inside the
        Backups allocation: the limit, total use, and its own share."""
        sample = self.sample()
        sizes = (sample or {}).get("sizes", {})
        used = self.used()
        return {
            "limit_bytes": self.allocations()["backups_limit_bytes"],
            "used_bytes": used["backups"],
            "measured_at": (sample or {}).get("measured_at"),
            "policy": "delete_oldest",
            "keep_latest_per_source": 1,
            "repositories": [
                {"id": "companion", "used_bytes": sizes.get("companion_recovery")},
                {"id": "primary", "used_bytes": sizes.get("restic_repository")},
                {"id": "device_backups", "used_bytes": used["device_backups"]},
            ],
        }
