"""Tells the owner when the Pi goes silent, without a second server.

A Pi without power cannot send anything, so the message is left with ntfy in
advance: each beat schedules "no signal" for a while ahead and replaces the one
before it (same sequence ID). While beats arrive nothing is delivered. When
they stop, for any reason, ntfy delivers the last one, once.

The notifier only beats after its own checks have run, so a hung or failing
monitor is reported the same way.
"""
from __future__ import annotations

import json
import time

import httpx

from .db import Database

KEY = "heartbeat"
SEQUENCE_ID = "home-services-heartbeat"
RETRY_SECONDS = 60


def _length(seconds: float) -> str:
    return f"{seconds / 3600:.1f} hours" if seconds >= 5400 else f"{max(1, round(seconds / 60))} minutes"


def _at(when: float) -> str:
    return time.strftime("%b %-d at %H:%M %Z", time.localtime(when))


class Heartbeat:
    def __init__(self, db: Database, minutes: int, *, clock=time.time):
        self.db, self.delay, self.clock = db, minutes * 60, clock
        self.refresh = self.delay / 3  # two beats may fail before the alarm is due
        self._next = 0.0

    def beat(self, client: httpx.Client, url: str) -> dict | None:
        """Postpone the alarm. Returns the silence that ended, if it was delivered."""
        now = self.clock()
        if not self.delay or now < self._next:
            return None
        self._next = now + RETRY_SECONDS
        body = (f"Home Services last checked in on {_at(now)}. The Pi may have lost power or internet, or its monitoring stopped. "
                "Recording and backups may be paused. One message follows when it is back.")
        client.post(url, content=body.encode(), timeout=15, headers={
            "Title": "No signal from the Raspberry Pi", "Priority": "high", "Tags": "warning",
            "Sequence-ID": SEQUENCE_ID, "Delay": f"{self.delay}s"}).raise_for_status()
        self._next = now + self.refresh
        last = json.loads(self.db.get_meta(KEY) or "{}")
        self.db.set_meta(KEY, json.dumps({"sent_at": now, "due_at": now + self.delay}))
        if last and now > last["due_at"]:
            return {"since": last["sent_at"], "seconds": now - last["sent_at"]}
        return None


def describe(silence: dict) -> tuple[str, str]:
    return "Raspberry Pi is back", f"Home Services is checking in again after {_length(silence['seconds'])} without a signal, since {_at(silence['since'])}."
