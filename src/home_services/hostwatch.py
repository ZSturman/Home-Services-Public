"""Notices that the host went down without shutting down.

The notifier records a heartbeat while it runs and marks an orderly stop when
systemd asks it to exit. After a boot with a new boot ID, a heartbeat with no
later orderly stop means the host lost power, crashed or was reset.

The Pi has no battery-backed clock, so right after a boot its time can be
hours behind. Nothing is concluded until the system clock is synchronized.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .db import Database

KEY = "host_watch"
HEARTBEAT_SECONDS = 30
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
UPTIME = Path("/proc/uptime")
CLOCK_SYNCED = Path("/run/systemd/timesync/synchronized")
RESET_STATUS = Path("/proc/device-tree/chosen/bootloader/rsts")
POWER_ON_RESET = 0x1000  # PM_RSTS_HADPOR on Raspberry Pi


def _read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def reset_reason(path: Path = RESET_STATUS) -> str | None:
    """`power_on` when the hardware reports power was removed and restored."""
    try:
        value = int.from_bytes(path.read_bytes()[:4], "big")
    except OSError:
        return None
    return "power_on" if value & POWER_ON_RESET else "reset" if value else None


class HostWatch:
    def __init__(self, db: Database, *, boot_id=lambda: _read(BOOT_ID), clock=time.time,
                 uptime=lambda: float((_read(UPTIME) or "0").split()[0]), synced=CLOCK_SYNCED.exists, reason=reset_reason):
        self.db, self.boot_id, self.clock, self.uptime, self.synced, self.reason = db, boot_id, clock, uptime, synced, reason
        self._last_write = 0.0

    def _load(self) -> dict:
        raw = self.db.get_meta(KEY)
        return json.loads(raw) if raw else {}

    def _save(self, state: dict) -> None:
        self.db.set_meta(KEY, json.dumps(state, sort_keys=True))

    def beat(self) -> dict | None:
        """Record that the host is up. Returns an outage found after a boot."""
        boot = self.boot_id()
        if boot is None:
            return None  # not Linux: development machines
        if not self.synced():
            return None
        now, state = self.clock(), self._load()
        if state.get("boot_id") == boot:
            if now - self._last_write >= HEARTBEAT_SECONDS:
                self._last_write = now
                self._save({**state, "alive_at": now, "stopped_at": None})
            return None
        outage = None
        if state.get("alive_at"):
            started = now - self.uptime()
            stopped = state.get("stopped_at")
            outage = {"boot_id": boot, "clean": stopped is not None, "down_at": stopped or state["alive_at"], "up_at": started,
                      "seconds": max(0.0, started - (stopped or state["alive_at"])), "reason": self.reason()}
        self._last_write = now
        history = ([outage] if outage else []) + state.get("history", [])
        self._save({"boot_id": boot, "alive_at": now, "stopped_at": None, "history": history[:20]})
        return outage

    def stopping(self) -> None:
        """An orderly stop. A restart in the same boot clears it on the next beat."""
        state = self._load()
        if state.get("boot_id") and state["boot_id"] == self.boot_id():
            self._save({**state, "stopped_at": self.clock()})

    def alive_at(self) -> float | None:
        return self._load().get("alive_at")

    def history(self) -> list[dict]:
        return self._load().get("history", [])


def describe(outage: dict) -> tuple[str, str]:
    """(title, body) of the notification for an unclean outage."""
    seconds = outage["seconds"]
    if seconds >= 5400:
        length = f"about {seconds / 3600:.1f} hours"
    else:
        length = f"about {max(1, round(seconds / 60))} minutes"
    at = time.strftime("%b %-d at %H:%M %Z", time.localtime(outage["down_at"]))
    cause = ("The hardware reports that power was removed. Check its power supply, cable, outlet or smart plug."
             if outage["reason"] == "power_on" else "It did not shut down normally. Recent Pi warnings may show why.")
    return "Raspberry Pi restarted unexpectedly", f"It stopped around {at} and was down for {length}. {cause} Recording and backups were paused."
