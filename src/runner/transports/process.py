"""Transport that runs commands and touches files on the local machine."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess

from runner.transports.local_files import LocalFiles


class ProcessTransport(LocalFiles):
    """Executes everything as a subprocess of the current machine."""

    def __init__(self, launch_timeout: float) -> None:
        super().__init__(launch_timeout)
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
        max_duration: float | None = None,  # noqa: ARG002 no host-side timeout locally
    ) -> None:
        # Own session instead of nohup, macOS nohup dies with "can't detach
        # from console" under launchd services such as the CI runner.
        # Drop any that have since finished so the map stays bounded and
        # their zombies get reaped (poll()) rather than masking a run's group.
        for done in [p for p, proc in self._spawned.items() if proc.poll() is not None]:
            del self._spawned[done]
        proc = await asyncio.to_thread(
            subprocess.Popen,
            ["bash", script],
            cwd=workdir,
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
