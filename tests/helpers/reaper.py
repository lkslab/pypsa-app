"""Keep a killed pytest from leaking the subprocesses its session fixtures started."""

import os
import signal
import subprocess
import sys
from types import FrameType

# Polls once a second. Kills the target once its parent (pytest) is gone, or exits
# once the target is. Reparenting marks the owner's death, so an unreaped
# zombie owner still counts as gone. Escalates to SIGKILL, since some servers
# ignore SIGTERM.
_WATCHDOG = """
import os, signal, sys, time
owner, target = int(sys.argv[1]), int(sys.argv[2])
def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True
while os.getppid() == owner and alive(target):
    time.sleep(1)
if os.getppid() != owner:
    try:
        os.kill(target, signal.SIGTERM)
        for _ in range(50):
            time.sleep(0.1)
            if not alive(target):
                break
        else:
            os.kill(target, signal.SIGKILL)
    except ProcessLookupError:
        pass
"""


def _interrupt(signum: int, _frame: FrameType | None) -> None:
    # A second signal falls back to the default and kills outright.
    signal.signal(signum, signal.SIG_DFL)
    raise KeyboardInterrupt(f"received {signal.Signals(signum).name}")


def unwind_on_termination() -> None:
    """Turn SIGTERM and SIGHUP into KeyboardInterrupt, so session fixtures tear down."""
    for sig in (signal.SIGTERM, signal.SIGHUP):
        try:
            if signal.getsignal(sig) is signal.SIG_DFL:
                signal.signal(sig, _interrupt)
        except ValueError:
            return  # not the main thread


def watch(target_pid: int) -> subprocess.Popen[bytes]:
    """Start a detached watchdog that kills `target_pid` once this process dies.

    Covers SIGKILL, which no handler can catch. Own session, so a terminal
    Ctrl-C reaches pytest's normal teardown instead of the watchdog.
    """
    return subprocess.Popen(
        [sys.executable, "-c", _WATCHDOG, str(os.getpid()), str(target_pid)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
