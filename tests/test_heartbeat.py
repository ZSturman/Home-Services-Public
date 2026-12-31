"""Silence alarm held by ntfy, and the watch on stopped services."""
import dataclasses
import subprocess

import httpx
import pytest

from home_services import monitor, worker
from home_services.config import ConfigError, load_config
from home_services.heartbeat import Heartbeat, describe


class Ntfy:
    """ntfy's documented behaviour: a scheduled message is replaced by the next with the same sequence ID until it is due."""

    def __init__(self, clock):
        self.clock, self.up, self.pending, self.phone, self.posts = clock, True, None, [], 0

    def settle(self):
        if self.pending and self.clock() >= self.pending[0]:
            self.phone.append(self.pending[1])
            self.pending = None

    def handle(self, request):
        self.settle()
        if not self.up:
            raise httpx.ConnectError("offline")
        self.posts += 1
        assert request.headers["Sequence-ID"] == "home-services-heartbeat"
        self.pending = (self.clock() + int(request.headers["Delay"][:-1]), request.headers["Title"])
        return httpx.Response(200)


@pytest.fixture
def rig(env):
    class R:
        now = 1_000_000.0
    r = R()
    r.ntfy = Ntfy(lambda: r.now)
    r.client = httpx.Client(transport=httpx.MockTransport(r.ntfy.handle))
    r.new = lambda: Heartbeat(env.s.db, 30, clock=lambda: r.now)
    r.beat = r.new()

    def run(seconds, beating=True):
        silences = []
        for _ in range(int(seconds // 5)):
            r.now += 5
            if beating:
                try:
                    silences.append(r.beat.beat(r.client, "https://ntfy.example/topic"))
                except httpx.HTTPError:
                    pass
            r.ntfy.settle()
        return [x for x in silences if x]
    r.run = run
    return r


def test_a_healthy_day_sends_nothing_and_stays_inside_the_message_limit(rig):
    assert rig.run(86400) == [] and rig.ntfy.phone == []
    assert rig.ntfy.posts <= 145


def test_power_loss_gives_one_alarm_and_one_recovery(rig):
    rig.run(3600)
    rig.run(13.5 * 3600, beating=False)
    assert rig.ntfy.phone == ["No signal from the Raspberry Pi"]
    rig.beat = rig.new()  # a new process after the boot
    [silence] = rig.run(3600)
    title, body = describe(silence)
    assert title == "Raspberry Pi is back" and "13." in body
    assert rig.ntfy.phone == ["No signal from the Raspberry Pi"]


def test_short_network_loss_is_quiet_and_a_long_one_alarms_once(rig):
    rig.run(3600)
    rig.ntfy.up = False
    rig.run(15 * 60)
    rig.ntfy.up = True
    assert rig.run(3600) == [] and rig.ntfy.phone == []
    rig.ntfy.up = False
    rig.run(3 * 3600)
    rig.ntfy.up = True
    assert len(rig.run(3600)) == 1 and len(rig.ntfy.phone) == 1


@pytest.mark.parametrize("broken,beats", [(False, 1), (True, 0)])
def test_notifier_only_beats_when_its_own_checks_ran(env, monkeypatch, broken, beats):
    s, sent = env.s, []
    config = dataclasses.replace(s.config, notifications=dataclasses.replace(s.config.notifications, heartbeat_minutes=30))
    monkeypatch.setattr(s, "config", config)
    monkeypatch.setattr(s.outbox, "ntfy_url", lambda: "https://ntfy.example/topic")
    monkeypatch.setattr("home_services.hostwatch.HostWatch.beat", lambda self: None)
    monkeypatch.setattr("home_services.heartbeat.Heartbeat.beat", lambda *a: sent.append(1))

    def tick(self, **kw):
        if broken:
            raise RuntimeError("stuck")
        return {"enqueued": 0}
    monkeypatch.setattr(monitor.Monitor, "tick", tick)

    class OneLoop:
        requested = False

        def __init__(self):
            self.event = self

        def wait(self, seconds):
            self.requested = True
    monkeypatch.setattr(worker, "Stop", OneLoop)
    monkeypatch.setattr("home_services.hostwatch.CLOCK_SYNCED", type("P", (), {"exists": staticmethod(lambda: True)}))
    monkeypatch.setattr("home_services.hostwatch.HostWatch.__init__", lambda self, db: setattr(self, "synced", lambda: True))
    monkeypatch.setattr("home_services.hostwatch.HostWatch.stopping", lambda self: None)
    worker.run_notifier(s)
    assert len(sent) == beats


def test_stopped_service_is_one_message_then_one_recovery(env, monkeypatch):
    s, state = env.s, {"gateway": "active", "url": 200}
    n = dataclasses.replace(s.config.notifications, watch_units=("a.service", "gateway.service"), watch_urls=("https://pi.example/healthz",))
    monkeypatch.setattr(s, "config", dataclasses.replace(s.config, notifications=n))
    monkeypatch.setattr(monitor, "LOW_STATE_STORE_BYTES", 0)
    monkeypatch.setattr(monitor.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 3, f"active\n{state['gateway']}\n", ""))
    monkeypatch.setattr(monitor.httpx, "get", lambda *a, **k: httpx.Response(state["url"]))
    m = monitor.Monitor(s)

    def minutes(count):
        return sum((env.clock.advance(60), m.tick(include_backups=False)["enqueued"])[1] for _ in range(count))
    assert minutes(3) == 0
    state["gateway"] = "failed"
    assert minutes(2) == 0  # an ordinary restart is not announced
    assert minutes(30) == 1
    state["gateway"] = "active"
    assert minutes(5) == 1
    state["url"] = 502
    assert minutes(30) == 1
    bodies = [x["body"] for x in s.db.all("SELECT body FROM outbox ORDER BY created_at, id")]
    assert bodies[0].startswith("gateway is failed.") and bodies[2].startswith("pi.example does not answer.")


def test_heartbeat_length_is_validated(env):
    env.config_path.write_text(env.config_path.read_text() + "\n[notifications]\nheartbeat_minutes = 5\n")
    with pytest.raises(ConfigError, match="heartbeat_minutes"):
        load_config(env.config_path)
