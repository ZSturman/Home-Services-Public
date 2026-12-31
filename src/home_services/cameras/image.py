"""Is the camera's picture usable? A fresh, playable stream can still show nothing.

The recorder already decodes 160x90 grey frames for motion. This looks at one
frame per segment and tracks how long the picture has been:

- ok:     there is a picture.
- dark:   very little light. Normal at night, so it only becomes a problem
          after `image_dark_alert_hours`, longer than any winter night.
- blank:  completely uniform black, without the faint noise a sensor gives in
          a dark room: a closed privacy shutter, a covered lens or a failed
          sensor. Reported after BLANK_SECONDS.
- covered: light arrives but nothing has an edge: a hand, cloth, tape or fog
          right in front of the lens. Reported after COVERED_SECONDS.
- frozen: a lit picture that does not change at all, not even sensor noise.
          Reported after FROZEN_SECONDS.

Calibrated on the Pi's Brio 101: unlit nights averaged 2.38-3.03 with pixels
from 2 to 7, a closed shutter 2.00 with pixels 2-3, and consecutive lit frames
differed in at least 32% of pixels. The scaled frame averages the noise away: the
darkest nights hold only the values 2 and 3 as well, but about 40% of their
pixels are 3, against almost none behind the shutter. So the share of pixels off
the commonest value is needed too, not only the brightness and the range.
"""
from __future__ import annotations

from dataclasses import dataclass

DARK_MEAN = 8.0
BLANK_MEAN = 2.5
BLANK_SPREAD = 1
BLANK_NOISE = 0.05  # share of pixels that differ from the commonest value
FROZEN_FRACTION = 0.002
BLANK_SECONDS = 1800
FROZEN_SECONDS = 300
COVERED_DETAIL = 0.6  # mean step between neighbouring pixels, in grey levels
COVERED_SECONDS = 600
WIDTH = 160
CHECK_STALE_SECONDS = 60
CONTRADICTIONS = 3  # consecutive different samples needed to leave a condition
PROBLEMS = ("blank", "covered", "frozen", "dark_too_long")

MESSAGES = {
    "ok": "The camera shows a picture.",
    "dark": "The room is too dark to see anything.",
    "blank": "The picture is completely black. Check the camera's privacy shutter and lens.",
    "covered": "Something is blocking the camera's view. Check for an object, cover or condensation on the lens.",
    "frozen": "The picture has stopped changing. Restart the camera stream or reconnect the camera.",
    "dark_too_long": "There has been no visible picture for longer than a night. Check the camera's privacy shutter, lens and room light.",
    "unknown": "The picture has not been checked recently.",
}


def detail(frame: bytes, width: int = WIDTH) -> float:
    """Average step to the pixel on the right and the one below: how much there is to see."""
    right = sum(abs(a - b) for a, b in zip(frame, frame[1:]))
    below = sum(abs(a - b) for a, b in zip(frame, frame[width:]))
    return (right + below) / (2 * len(frame))


def classify(frame: bytes, previous: bytes | None) -> str:
    mean = sum(frame) / len(frame)
    if mean < DARK_MEAN:
        noise = 1 - max(frame.count(v) for v in set(frame)) / len(frame)
        return "blank" if mean <= BLANK_MEAN and max(frame) - min(frame) <= BLANK_SPREAD and noise < BLANK_NOISE else "dark"
    if previous is not None and len(previous) == len(frame):
        if frame == previous or sum(a != b for a, b in zip(frame, previous)) / len(frame) < FROZEN_FRACTION:
            return "frozen"
    return "covered" if detail(frame) < COVERED_DETAIL else "ok"


@dataclass
class ImageHealth:
    condition: str = "unknown"
    since: float | None = None       # start of the current condition
    dark_since: float | None = None  # start of the dark-or-blank period
    last_usable_at: float | None = None
    checked_at: float | None = None
    _previous: bytes | None = None
    _other: int = 0
    _other_since: float | None = None

    def reset_stream(self) -> None:
        self._previous = None

    def update(self, frame: bytes, now: float) -> None:
        seen = classify(frame, self._previous)
        self._previous, self.checked_at = frame, now
        self._judge(seen, now)
        if seen == self.condition == "ok":  # one odd frame after a stream restart is not a picture
            self.last_usable_at = now

    def _judge(self, seen: str, now: float) -> None:
        if seen == self.condition:
            self._other, self._other_since = 0, None
            return
        # One odd frame (compression, a passing shadow) does not restart the clock.
        self._other += 1
        self._other_since = self._other_since if self._other_since is not None else now
        if self.condition != "unknown" and self._other < CONTRADICTIONS:
            return
        self.condition, self.since = seen, self._other_since
        self._other, self._other_since = 0, None
        if seen in ("dark", "blank"):
            self.dark_since = self.dark_since if self.dark_since is not None else self.since
        else:
            self.dark_since = None


def load(db, camera_id: str) -> ImageHealth:
    row = db.one("SELECT * FROM camera_image WHERE camera_id=?", (camera_id,))
    if row is None:
        return ImageHealth()
    return ImageHealth(row["condition"], row["since"], row["dark_since"], row["last_usable_at"], row["checked_at"])


def save(db, camera_id: str, h: ImageHealth) -> None:
    db.execute("INSERT INTO camera_image (camera_id, condition, since, dark_since, last_usable_at, checked_at) VALUES (?,?,?,?,?,?)"
               " ON CONFLICT(camera_id) DO UPDATE SET condition=excluded.condition, since=excluded.since, dark_since=excluded.dark_since,"
               " last_usable_at=excluded.last_usable_at, checked_at=excluded.checked_at",
               (camera_id, h.condition, h.since, h.dark_since, h.last_usable_at, h.checked_at))


def evaluate(h: ImageHealth, now: float, dark_alert_hours: float) -> str:
    """ok | dark | blank | covered | frozen | dark_too_long | unknown"""
    if h.checked_at is None or h.since is None or now - h.checked_at > CHECK_STALE_SECONDS:
        return "unknown"
    held = now - h.since
    if h.condition == "frozen":
        return "frozen" if held >= FROZEN_SECONDS else "ok"
    if h.condition == "covered":
        return "covered" if held >= COVERED_SECONDS else "ok"
    if h.condition == "blank" and held >= BLANK_SECONDS:
        return "blank"
    if h.condition in ("dark", "blank"):
        dark = now - (h.dark_since if h.dark_since is not None else h.since)
        return "dark_too_long" if dark >= dark_alert_hours * 3600 else "dark"
    return h.condition
