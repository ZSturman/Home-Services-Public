"""One process per role. systemd starts each worker once; this also stops a
second one started by hand from recording the camera twice or sending every
alert twice."""
from __future__ import annotations

import fcntl
import os
from pathlib import Path


class AlreadyRunning(RuntimeError):
    pass


def hold(data_dir: Path, role: str) -> int:
    """Take the role's lock until this process ends, however it ends. The
    descriptor is not inherited, so a surviving ffmpeg or restic cannot keep it."""
    fd = os.open(data_dir / f"{role}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise AlreadyRunning(f"{role} is already running for {data_dir}; not starting a second one") from None
    return fd
