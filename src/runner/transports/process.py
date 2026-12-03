"""Transport that runs commands and touches files on the local machine."""

from __future__ import annotations

import asyncio
import math
import os
import signal
import subprocess
from typing import TYPE_CHECKING

from runner.transports.local_files import LocalFiles

if TYPE_CHECKING:
    from collections.abc import Mapping

# Runs the script and a deadline watchdog in one process group. The watchdog
# ignores TERM so its group-wide TERM does not stop it before the KILL. The
# script runs in the foreground: bash then holds the TERM trap until it exits,
# whereas a trap interrupting `wait` can lose the exit status and hang the next
# `wait` forever. A terminate signals the whole group, so the trap only records
# it. It goes in before anything is spawned, as an earlier TERM would kill the
# supervisor and leave the watchdog running until the deadline.
_SUPERVISOR = """
termed=
trap 'termed=1' TERM
(
  trap '' TERM
  sleep "$2"
  kill -TERM 0
  sleep "$3"
  kill -KILL 0
) &
dog=$!
if [ -z "$termed" ]; then
  bash "$1"
  status=$?
else
  status=143
fi
kill -STOP "$dog" 2>/dev/null
pkill -KILL -P "$dog" 2>/dev/null
kill -KILL "$dog" 2>/dev/null
if [ -n "$termed" ]; then
  ( trap '' TERM; sleep "$3"; kill -KILL 0 ) &
fi
exit "$status"
"""


class ProcessTransport(LocalFiles):
    """Executes everything as a subprocess of the current machine."""

    def __init__(
        self,
        launch_timeout: float,
        *,
        env: Mapping[str, str] | None = None,
        duration_grace: float = 30.0,
    ) -> None:
        super().__init__(launch_timeout, env=env)
        # Seconds between the deadline's TERM and the final KILL.
        self._duration_grace = duration_grace
        # Detached runs we spawned, kept so we can reap them. An unreaped
        # child lingers as a zombie whose group leader still answers
        # `killpg(.., 0)`, masking a killed run as alive (see `_signal`).
        self._spawned: dict[int, subprocess.Popen[bytes]] = {}

    async def spawn_detached(
        self,
        script: str,
        *,
        job_id: str,  # noqa: ARG002 unused, the pid file is this transport's handle
        workdir: str,
        max_duration: float | None = None,
    ) -> None:
        # Own session instead of nohup, macOS nohup dies with "can't detach
        # from console" under launchd services such as the CI runner.
        # Drop any that have since finished so the map stays bounded and
        # their zombies get reaped (poll()) rather than masking a run's group.
        for done in [p for p, proc in self._spawned.items() if proc.poll() is not None]:
            del self._spawned[done]
        argv = ["bash", script]
        if max_duration is not None:
            argv = [
                "bash",
                "-c",
                _SUPERVISOR,
                "pypsa-run",
                script,
                str(math.ceil(max_duration)),
                str(self._duration_grace),
            ]
        proc = await asyncio.to_thread(
            subprocess.Popen,
            argv,
            cwd=workdir,
            env=self._env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self._spawned[proc.pid] = proc

    async def is_alive(self, job_id: str, workdir: str) -> bool:
        pid = await self.read_pid(job_id, workdir)
        if pid is None:
            return await self._launching(job_id, workdir)
        return await self._signal(pid, 0)

    async def terminate(
        self, job_id: str, workdir: str, *, force: bool = False
    ) -> bool:
        pid = await self.read_pid(job_id, workdir)
        if pid is None:
            return False
        return await self._signal(pid, signal.SIGKILL if force else signal.SIGTERM)

    async def release(self, job_id: str, workdir: str) -> None:
        """A plain process needs no resource release beyond exiting."""

    async def _signal(self, pid: int, sig: int) -> bool:
        def _kill() -> bool:
            # Reap first if this is one of ours and it has exited, else its
            # zombie leader would still answer killpg and read as alive.
            proc = self._spawned.get(pid)
            if proc is not None and proc.poll() is not None:
                del self._spawned[pid]
            try:
                os.killpg(os.getpgid(pid), sig)
            except ProcessLookupError:
                return False
            return True

        return await asyncio.to_thread(_kill)

    async def probe(self) -> str | None:
        """Local execution is always reachable."""
        return None
