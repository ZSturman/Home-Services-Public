"""Regressions from December 2026: a covered camera reported as healthy for a
week, two power losses nobody was told about, and tokens about to expire
without warning."""
from __future__ import annotations

import random

import pytest

from home_services.cameras import image
from home_services.hostwatch import HostWatch, describe
from home_services.monitor import Monitor

W = 160 * 90
rng = random.Random(1)


def covered():  # measured: every pixel 2, a few 3
    return bytes(2 if rng.random() > 0.0003 else 3 for _ in range(W))


def night():  # measured: mean 3.0, pixels 2-7
    return bytes(3 if rng.random() < 0.985 else rng.choice([2, 4, 5, 6, 7]) for _ in range(W))


def lit():
    return bytes(120 + (i % 80) + rng.choice([-1, 0, 1]) for i in range(W))


def blocked():  # a hand or cloth close to the lens: light, a soft gradient, sensor noise, no edges
    return bytes(90 + (i % 160) // 16 + (rng.random() < 0.1) for i in range(W))


def feed(h, frame, start, seconds, step=60):
    # The recorder checks every segment (about 2 s); a coarser step only loses resolution.
    t = start
    while t <= start + seconds:
        h.update(frame() if callable(frame) else frame, t)
        t += step
    return t - step


def state(h, now):
    return image.evaluate(h, now, 18)


def test_covered_lens_is_reported_after_half_an_hour_and_clears():
    h = image.ImageHealth()
    t = feed(h, lit, 0, 600)
    assert state(h, t) == "ok" and h.last_usable_at == t
    t2 = feed(h, covered, t + 60, 1200)
    assert state(h, t2) == "dark"  # not yet certain
    t3 = feed(h, covered, t2 + 60, 1200)
    assert state(h, t3) == "blank" and h.last_usable_at == t
    h.update(lit(), t3 + 60)  # the first frame after a stream restart, December 27
    t3 = feed(h, covered, t3 + 120, 300)
    assert state(h, t3) == "blank" and h.last_usable_at == t
    t4 = feed(h, lit, t3 + 60, 300)
    assert state(h, t4) == "ok"


def test_an_unlit_room_whose_noise_was_scaled_away_is_dark_not_blank():
    # December 27, 22:25: the lights went out; mean 2.40-2.48, only the values 2 and 3.
    unlit = lambda: bytes(3 if rng.random() < 0.42 else 2 for _ in range(W))
    h = image.ImageHealth()
    t = feed(h, lit, 0, 600)
    t = feed(h, unlit, t + 60, 8 * 3600)
    assert state(h, t) == "dark"
    t = feed(h, covered, t + 60, 2400)  # the shutter closes during the night
    assert state(h, t) == "blank"


def test_blocked_view_is_told_apart_from_a_black_one_and_from_a_real_picture():
    h = image.ImageHealth()
    t = feed(h, lit, 0, 600)
    t = feed(h, blocked, t + 60, 400)
    assert state(h, t) == "ok"  # someone standing close for a few minutes
    t = feed(h, blocked, t + 60, 600)
    assert state(h, t) == "covered"
    t = feed(h, covered, t + 60, 2400)
    assert state(h, t) == "blank"
    t = feed(h, lit, t + 60, 300)
    assert state(h, t) == "ok"


def test_a_long_winter_night_is_not_a_problem_but_a_dark_day_is():
    h = image.ImageHealth()
    t = feed(h, lit, 0, 600)
    dusk = t
    t = feed(h, night, t + 60, 16 * 3600)
    assert state(h, t) == "dark"
    t = feed(h, night, t + 60, 3 * 3600)
    assert state(h, t) == "dark_too_long" and h.dark_since <= dusk + 120


def test_darkness_is_measured_across_dark_and_blank():
    h = image.ImageHealth()
    t = feed(h, night, 0, 12 * 3600)
    for _ in range(8):  # flickering between the two never restarts the clock
        t = feed(h, covered, t + 60, 1200)
        t = feed(h, night, t + 60, 1200)
    t = feed(h, night, t + 60, 2 * 3600)
    assert state(h, t) == "dark_too_long"


def test_frozen_picture():
    h, still = image.ImageHealth(), lit()
    t = feed(h, lit, 0, 300)
    t = feed(h, still, t + 60, 240)
    assert state(h, t) == "ok"
    t = feed(h, still, t + 60, 420)
    assert state(h, t) == "frozen"


def test_one_odd_frame_does_not_restart_the_clock_and_old_checks_are_unknown():
    h = image.ImageHealth()
    t = feed(h, covered, 0, 1500)
    h.update(lit(), t + 60)
    t = feed(h, covered, t + 120, 600)
    assert state(h, t) == "blank"
    assert state(h, t + 120) == "unknown"
    assert image.evaluate(image.ImageHealth(), 0, 18) == "unknown"


def test_state_survives_a_worker_restart(env):
    h = image.ImageHealth()
    t = feed(h, covered, 1000, 1200)
    image.save(env.s.db, "cam", h)
    again = image.load(env.s.db, "cam")
    t = feed(again, covered, t + 60, 900)
    assert state(again, t) == "blank" and again.since == h.since


@pytest.fixture
def recording(env, tmp_path, monkeypatch):
    """The fixture camera with a live recorder and a fresh playlist."""
    import os
    from dataclasses import replace
    s, now = env.s, env.clock.now()
    playlist = tmp_path / "index.m3u8"
    playlist.write_text("#EXTM3U\n")
    os.utime(playlist, (now, now))
    cams = replace(s.config.cameras, engine="hls-recorder", devices=(replace(s.config.cameras.devices[0], source=str(playlist)),))
    config = replace(s.config, cameras=cams)
    s.config = s.cameras.config = config
    s.db.execute("INSERT INTO camera_status (camera_id, recorder_heartbeat_at, last_segment_at, state, detail, updated_at)"
                 " VALUES (?,?,?,'recording','',?)", (cams.devices[0].id, now, now, now))
    return env, cams.devices[0].id, now


def test_black_video_is_not_a_healthy_camera(recording, monkeypatch):
    from home_services import monitor
    monkeypatch.setattr(monitor, "LOW_STATE_STORE_BYTES", 0)
    env, cam, now = recording
    s = env.s
    assert s.cameras.status(cam)["state"] == "recording" and s.cameras.status(cam)["image"]["state"] == "unknown"
    s.db.execute("INSERT INTO camera_image VALUES (?, 'blank', ?, ?, ?, ?)", (cam, now - 7200, now - 7200, now - 7300, now))
    st = s.cameras.status(cam)
    assert st["state"] == "image_unavailable" and st["recording"] is True and "privacy shutter" in st["reason"]
    assert st["image"]["usable"] is False and st["image"]["last_usable_at"]
    caps = s.cameras.capabilities(cam)
    assert caps["live_view"]["state"] == caps["snapshot"]["state"] == "available"  # still viewable, to check a repair
    ready = s.module_readiness()["cameras"]
    assert ready["state"] == "degraded" and "image unavailable" in ready["reason"]
    m = Monitor(s)
    m.tick(include_backups=False)
    m.tick(include_backups=False)
    assert [x["title"] for x in s.outbox.list()] == ["Camera shows no usable picture"]
    # A restart (not checked yet), a dark room or a stopped stream is not the picture coming back.
    for condition, checked in (("blank", now - 600), ("dark", now), ("covered", now)):
        s.db.execute("UPDATE camera_image SET condition=?, since=?, dark_since=?, checked_at=?", (condition, now, now, checked))
        m.tick(include_backups=False)
    s.db.execute("UPDATE camera_status SET recorder_heartbeat_at=?", (now - 9999,))
    m.tick(include_backups=False)
    s.db.execute("UPDATE camera_status SET recorder_heartbeat_at=?", (now,))
    s.db.execute("UPDATE camera_image SET condition='blank', since=?, checked_at=?", (now - 7200, now))
    m.tick(include_backups=False)
    assert [x["title"] for x in s.outbox.list()] == ["Camera shows no usable picture"]
    s.db.execute("UPDATE camera_image SET condition='ok', since=?", (now,))
    m.tick(include_backups=False)
    assert {x["title"] for x in s.outbox.list()} == {"Camera shows no usable picture", "Camera picture is back"}


class Host:
    def __init__(self, db):
        self.boot, self.now, self.up, self.synced = "boot-1", 1_000_000.0, 100.0, True
        self.watch = lambda: HostWatch(db, boot_id=lambda: self.boot, clock=lambda: self.now, uptime=lambda: self.up,
                                       synced=lambda: self.synced, reason=lambda: "power_on")


def test_power_loss_is_reported_once_with_its_length(env):
    host = Host(env.s.db)
    w = host.watch()
    assert w.beat() is None
    host.now += 60
    assert w.beat() is None
    alive = host.now
    # Power returns 13.5 hours later; the clock is wrong until it synchronizes.
    host.boot, host.now, host.up, host.synced = "boot-2", alive - 2000, 5, False
    w = host.watch()
    assert w.beat() is None
    host.now, host.up, host.synced = alive + 13.5 * 3600 + 30, 30, True
    outage = w.beat()
    assert outage["clean"] is False and outage["seconds"] == pytest.approx(13.5 * 3600)
    title, body = describe(outage)
    assert "unexpectedly" in title and "13.5 hours" in body and "power was removed" in body
    assert w.beat() is None and host.watch().beat() is None
    assert len(w.history()) == 1


def test_planned_reboot_is_not_unexpected(env):
    host = Host(env.s.db)
    w = host.watch()
    w.beat()
    w.stopping()
    host.boot, host.now, host.up = "boot-2", host.now + 60, 20
    assert host.watch().beat()["clean"] is True


def test_service_restart_then_power_loss_is_unexpected(env):
    host = Host(env.s.db)
    w = host.watch()
    w.beat()
    w.stopping()
    w = host.watch()  # systemctl restart, same boot
    host.now += 60
    w.beat()
    host.boot, host.now = "boot-2", host.now + 600
    assert host.watch().beat()["clean"] is False


def test_tokens_warn_before_expiry_and_renewal_keeps_the_secret(env, monkeypatch):
    from home_services import monitor
    from home_services.errors import Unauthenticated
    monkeypatch.setattr(monitor, "LOW_STATE_STORE_BYTES", 0)
    s = env.s
    token, info = s.tokens.create("Companion", ["jobs:read"], ttl_days=90)
    s.tokens.create("Abandoned", ["jobs:read"], ttl_days=90)
    s.tokens.create("Minutes", ["jobs:read"], ttl_days=0.01)
    m = Monitor(s)
    m.tick(include_backups=False)
    env.clock.advance(77 * 86400)
    s.tokens.authenticate(token)
    m.tick(include_backups=False)
    m.tick(include_backups=False)
    messages = s.db.all("SELECT * FROM outbox")
    assert len(messages) == 1 and "Companion expires in 13 days" in messages[0]["body"]
    assert token.split(".")[1] not in str([dict(x) for x in messages])
    renewed = s.tokens.renew(info["id"], 180)
    assert renewed["scopes"] == ["jobs:read"] and s.tokens.authenticate(token).name == "Companion"
    assert m.tick(include_backups=False)["active_problems"] == []
    env.clock.advance(181 * 86400)
    with pytest.raises(Unauthenticated, match="expired"):
        s.tokens.authenticate(token)
    with pytest.raises(ValueError, match="expired"):
        s.tokens.renew(info["id"], 180)
    s.tokens.revoke(info["id"])
    with pytest.raises(ValueError, match="revoked"):
        s.tokens.renew(info["id"], 1)


def test_observation_report_names_missing_samples():
    from home_services.observe import summarize
    base = {"units": {}, "doctor": {}, "host": {"mem_available": 2e9, "load5": 0.1}, "cameras": {}, "outbox": {"failed": 0}, "backups": []}
    samples = [{**base, "ts": t, "at": f"t{t}"} for t in (0, 900, 900 + 13.5 * 3600)]
    lines, problems = summarize(samples)
    assert any("13.5 h" in p for p in problems)
