"""Generic process supervision for a long-lived child: streamed output plus
reliable cleanup, and the keep-alive that goes with blocking on it.

`supervise` is the run flows' shared shape for shelling out to a workflow
driver: stream its stdout line by line and leave nothing behind — the whole
process group, however execution ends — a clean exit, `on_line` raising, or
Prefect's own cancellation `BaseException`. `heartbeat` is the accompanying
keep-alive: a caller blocked reading that stream still needs something
bumping a liveness marker on its behalf.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence
    from pathlib import Path

# How long a terminated process group gets before it is killed outright.
TERMINATE_GRACE = 10.0


def _signal_group(proc: subprocess.Popen[str], sig: int) -> None:
    """Signal the whole process group the child was started in.

    `start_new_session` makes the child its own group leader, so its pid is
    the group id and every process it spawned is a member.
    """
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, sig)


def _terminate_group(proc: subprocess.Popen[str]) -> None:
    """Leave no process behind: SIGTERM, a grace period, then SIGKILL."""
    if proc.poll() is not None:
        return
    _signal_group(proc, signal.SIGTERM)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=TERMINATE_GRACE)
    _signal_group(proc, signal.SIGKILL)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=TERMINATE_GRACE)


def supervise(
    argv: Sequence[str],
    *,
    cwd: Path,
    on_line: Callable[[str], None],
    env: Mapping[str, str] | None = None,
) -> int:
    """Run `argv`, forwarding each stdout line (no trailing newline) to
    `on_line`, and return its exit code.

    The whole process group is killed in `finally`, whatever gets this flow
    out of the loop — `on_line` raising, or Prefect's own cancellation
    `BaseException` — so nothing outlives the call. Unlike `run_command`,
    `env` is passed straight to `Popen` as the full environment, not overrides
    merged over `os.environ`.
    """
    proc = subprocess.Popen(  # noqa: S603
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    try:
        if proc.stdout is not None:
            with proc.stdout:
                for line in proc.stdout:
                    on_line(line.rstrip("\n"))
        return proc.wait()
    finally:
        _terminate_group(proc)


@contextmanager
def heartbeat(beat: Callable[[], None], interval: float) -> Iterator[None]:
    """Call `beat()` immediately, then every `interval` seconds, on a daemon
    thread that runs until the context exits and is then joined (5s timeout).
    """
    stop = threading.Event()

    def _loop() -> None:
        while True:
            beat()
            if stop.wait(interval):
                return

    thread = threading.Thread(target=_loop, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=5.0)


__all__ = ["TERMINATE_GRACE", "heartbeat", "supervise"]
