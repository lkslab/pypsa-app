"""Liveness checks for processes a test killed, counting zombies as dead.

An orphan reparents to pid 1, and in a container whose pid 1 does not reap
(a CI job container), a killed orphan stays a zombie, which `os.kill(pid, 0)`
still finds. On Linux `/proc` tells the zombie apart; elsewhere the signal
probe is all there is, and an init that reaps keeps it truthful.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from runner import control
from tests.support.waiting import wait_for

if TYPE_CHECKING:
    import uuid

_PROC = Path("/proc")


def _stat_fields(stat_path: Path) -> list[str] | None:
    """State, ppid, pgrp, ... of `/proc/<pid>/stat`, past the `(comm)` field."""
    try:
        text = stat_path.read_text()
    except OSError:
        return None
    return text[text.rindex(")") + 2 :].split()


def pid_alive(pid: int) -> bool:
    """True while `pid` exists and is not a zombie."""
    if not _PROC.is_dir():
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    fields = _stat_fields(_PROC / str(pid) / "stat")
    return fields is not None and fields[0] != "Z"


def group_alive(pgid: int) -> bool:
    """True while any non-zombie process is in process group `pgid`."""
    if not _PROC.is_dir():
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError):
            # macOS answers EPERM while the group is only dying zombies.
            return False
        return True
    for stat_path in _PROC.glob("[0-9]*/stat"):
        fields = _stat_fields(stat_path)
        if fields is not None and fields[0] != "Z" and int(fields[2]) == pgid:
            return True
    return False


def wait_dead(pid: int, timeout: float = 10.0) -> None:
    """Block until `pid` is gone, else fail at ``timeout``."""
    wait_for(
        lambda: True if not pid_alive(pid) else None,
        timeout=timeout,
        interval=0.05,
        message=f"process {pid} outlived the call",
    )


def wait_for_pid(workdir: Path, run_id: uuid.UUID, timeout: float = 30.0) -> int:
    """Read the runner's own control-directory pid file for this job."""
    pid_path = Path(control.control_file(str(workdir), str(run_id), control.PID_FILE))

    def _check() -> int | None:
        if not pid_path.is_file():
            return None
        text = pid_path.read_text().strip()
        return int(text) if text else None

    return wait_for(_check, timeout=timeout, message=f"{pid_path} was never written")
