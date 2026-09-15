"""Transport that runs commands and touches files on the local machine."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import subprocess
from pathlib import Path

from snakedispatch.transport import CommandResult, Transport, TransportError


class ProcessTransport(Transport):
    """Executes everything as a subprocess of the current machine."""

    def __init__(self) -> None:
        # Detached runs we spawned, kept so we can reap them. An unreaped
        # child lingers as a zombie whose group leader still answers
        # `killpg(.., 0)`, masking a killed run as alive (see kill_group).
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

    async def spawn_detached(self, script: str, *, cwd: str) -> None:
        # Own session instead of nohup, macOS nohup dies with "can't detach
        # from console" under launchd services such as the CI runner.
        # Drop any that have since finished so the map stays bounded and
        # their zombies get reaped (poll()) rather than masking a run's group.
        for done in [p for p, proc in self._spawned.items() if proc.poll() is not None]:
            del self._spawned[done]
        proc = await asyncio.to_thread(
            subprocess.Popen,
            ["bash", script],
            cwd=cwd,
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

    async def kill_group(self, pid: int, signal: int) -> bool:
        def _kill() -> bool:
            # Reap first if this is one of ours and it has exited, else its
            # zombie leader would still answer killpg and read as alive.
            proc = self._spawned.get(pid)
            if proc is not None and proc.poll() is not None:
                del self._spawned[pid]
            try:
                os.killpg(os.getpgid(pid), signal)
            except ProcessLookupError:
                return False
            return True

        return await asyncio.to_thread(_kill)

    async def remove_tree(self, path: str) -> None:
        await asyncio.to_thread(shutil.rmtree, path, ignore_errors=True)

    async def cancel_scheduler_jobs(self, workdir: str) -> None:
        """Local execution has no external scheduler, nothing to cancel."""

    async def probe(self) -> bool:
        """Local execution is always reachable."""
        return True
