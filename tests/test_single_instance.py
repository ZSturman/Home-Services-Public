import os
import signal
import subprocess
import sys
import time

import pytest

from home_services.single import AlreadyRunning, hold


def test_a_second_instance_is_refused_until_the_first_is_gone(tmp_path):
    code = ("import subprocess,sys,time; from pathlib import Path; from home_services.single import hold;"
            "hold(Path(sys.argv[1]), 'worker-camera');"
            "p = subprocess.Popen(['sleep', '30'], close_fds=False); print(p.pid, flush=True); time.sleep(30)")
    first = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], stdout=subprocess.PIPE, text=True)
    child = int(first.stdout.readline())
    try:
        with pytest.raises(AlreadyRunning):
            hold(tmp_path, "worker-camera")
        os.close(hold(tmp_path, "notifier"))  # other roles are independent
        first.kill()  # as after a crash: no cleanup runs, and its child survives
        first.wait()
        time.sleep(0.1)
        os.close(hold(tmp_path, "worker-camera"))
    finally:
        first.kill()
        os.kill(child, signal.SIGKILL)


@pytest.mark.parametrize("command,role", [(["worker", q], f"worker-{q}") for q in ("camera", "storage", "backup")] + [(["notifier"], "notifier")])
def test_every_background_command_refuses_to_run_twice(env, monkeypatch, capsys, command, role):
    from home_services import cli
    monkeypatch.setattr(cli, "_services", lambda args: env.s)
    held = hold(env.s.config.data_dir, role)
    try:
        assert cli.main(command) == 1  # returns instead of starting its loop
        assert "already running" in capsys.readouterr().err
    finally:
        os.close(held)
