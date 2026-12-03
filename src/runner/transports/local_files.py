"""Host-side files, commands and the launch window shared by local transports.

`LocalFiles` is the base of `ProcessTransport` and the microVM transport, whose
runs both live on host paths. Liveness, termination and release stay with the
subclasses.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING

from runner import control
from runner.errors import TransportError
from runner.transport import CommandResult, Transport

if TYPE_CHECKING:
    from collections.abc import Mapping


class LocalFiles(Transport):
    """Runs commands and touches files on the local machine."""

    def __init__(
        self, launch_timeout: float, *, env: Mapping[str, str] | None = None
    ) -> None:
        # Environment of every subprocess, None inherits the parent's.
        self._env = env
        # How long a launched run may lack a pid file before it reads as never started.
        self._launch_timeout = launch_timeout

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
            env=self._env,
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

    async def write_file(
        self,
        path: str,
        content: str,
        *,
        executable: bool = False,
        private: bool = False,
    ) -> None:
        def _write() -> None:
            p = Path(path)
            p.parent.mkdir(parents=True, exist_ok=True)
            if private:
                # Created 0600, so the content is never readable at a wider mode.
                p.unlink(missing_ok=True)
                fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w") as f:
                    f.write(content)
                return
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

    async def remove_tree(self, path: str) -> None:
        await asyncio.to_thread(shutil.rmtree, path, ignore_errors=True)

    async def _launching(self, job_id: str, workdir: str) -> bool:
        """Whether `run.sh` is young enough that its pid file may still appear."""
        marker = str(control.control_file(workdir, job_id, control.RUN_SCRIPT))
        age = await self.age(marker)
        return age is not None and age < self._launch_timeout
