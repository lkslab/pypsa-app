"""Transport that runs commands and touches files on the local machine."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

from runner import control
from runner.errors import TransportError
from runner.transport import CommandResult, Transport


class ProcessTransport(Transport):
    """Executes everything as a subprocess of the current machine."""

    def __init__(self, launch_timeout: float) -> None:
        # How long a launched run may lack a pid file before it reads as never started.
        self._launch_timeout = launch_timeout
        # Detached runs we spawned, kept so we can reap them. An unreaped
        # child lingers as a zombie whose group leader still answers
        # `killpg(.., 0)`, masking a killed run as alive (see `_signal`).
        self._spawned: dict[int, subprocess.Popen[bytes]] = {}

    async def run(
        self,
        cmd: str,
        *,
        cwd: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 passed to asyncio.wait_for, not a context manager
    ) -> CommandResult:
        proc = await asyncio.create_subprocess_exec(
            "bash",
            "-c",
            cmd,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except TimeoutError as exc:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            msg = f"command timed out after {timeout}s: {cmd}"
            raise TransportError(msg) from exc
        exit_status = proc.returncode if proc.returncode is not None else -1
        return CommandResult(
            exit_status=exit_status,
            stdout=stdout.decode("utf-8", errors="replace"),
            stderr=stderr.decode("utf-8", errors="replace"),
        )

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

    async def write_file(
        self, path: str, content: str, *, executable: bool = False
    ) -> None:
        def _write() -> None:
            p = Path(path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
            if executable:
                p.chmod(0o755)

        await asyncio.to_thread(_write)

    async def read_range(self, path: str, offset: int, limit: int) -> bytes:
        def _read() -> bytes:
            p = Path(path)
            if not p.exists():
                return b""
            with p.open("rb") as f:
                f.seek(offset)
                return f.read(limit)

        return await asyncio.to_thread(_read)

    async def file_size(self, path: str) -> int | None:
        def _size() -> int | None:
            p = Path(path)
            if not p.exists():
                return None
            return p.stat().st_size

        return await asyncio.to_thread(_size)

    async def list_dir(self, path: str) -> list[str]:
        def _list() -> list[str]:
            p = Path(path)
            if not p.is_dir():
                return []
            return [child.name for child in p.iterdir()]

        return await asyncio.to_thread(_list)

    async def age(self, path: str) -> float | None:
        def _age() -> float | None:
            try:
                return time.time() - Path(path).stat().st_mtime
            except FileNotFoundError:
                return None

        return await asyncio.to_thread(_age)

    async def is_alive(self, job_id: str, workdir: str) -> bool:
        pid = await self.read_pid(job_id, workdir)
        if pid is None:
            return await self._launching(job_id, workdir)
        return await self._signal(pid, 0)

    async def _launching(self, job_id: str, workdir: str) -> bool:
        """Whether `run.sh` is young enough that its pid file may still appear."""
        marker = str(control.control_file(workdir, job_id, control.RUN_SCRIPT))
        age = await self.age(marker)
        return age is not None and age < self._launch_timeout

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

    async def remove_tree(self, path: str) -> None:
        await asyncio.to_thread(shutil.rmtree, path, ignore_errors=True)

    async def probe(self) -> str | None:
        """Local execution is always reachable."""
        return None
