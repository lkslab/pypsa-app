"""Transport that runs commands and touches files over a persistent SSH connection.

`asyncssh` is imported eagerly at module scope, exactly like the SlurmSSH
backend it replaces — this module is only ever imported lazily itself, via
`transports.ssh_transport()`, so a deployment that never selects SSH never
pays for the dependency.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shlex
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, TypeVar, cast

try:
    import asyncssh
except ImportError as _err:
    msg = (
        "asyncssh is required for the SSH transport. "
        "Install it with the server extra: uv sync --extra server"
    )
    raise ImportError(msg) from _err

from snakedispatch.transport import CommandResult, Transport, TransportError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from snakedispatch.transport import SSHConfig

logger = logging.getLogger(__name__)

T = TypeVar("T")


def _as_text(value: str | bytes | None) -> str:
    """Coerce asyncssh stdout/stderr to text. Commands run with default utf-8."""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value or ""


class SSHTransport(Transport):
    """A persistent asyncssh connection to one host, with an optional tunnel."""

    def __init__(self, config: SSHConfig) -> None:
        self._config = config
        self._tunnel: asyncssh.SSHClientConnection | None = None
        self._conn: asyncssh.SSHClientConnection | None = None
        self._lock = asyncio.Lock()

    async def _open_tunnel(self) -> asyncssh.SSHClientConnection | None:
        """Open a proxy-jump tunnel if configured, or return None."""
        cfg = self._config
        if not cfg.proxy_jump:
            return None
        jump_parts = cfg.proxy_jump.split("@", 1)
        jump_user = jump_parts[0] if len(jump_parts) == 2 else cfg.user  # noqa: PLR2004 2 parts means "@" was present in proxy_jump
        jump_host = jump_parts[-1]
        return await asyncio.wait_for(
            asyncssh.connect(
                jump_host,
                username=jump_user,
                client_keys=[cfg.key_path],
                known_hosts=None,
            ),
            timeout=cfg.command_timeout,
        )

    async def _get_conn(self) -> asyncssh.SSHClientConnection:
        """Return a persistent SSH connection, creating one if needed."""
        async with self._lock:
            if self._conn is not None and not self._conn.is_closed():
                return self._conn

            cfg = self._config
            connect_kwargs: dict[str, Any] = {
                "host": cfg.host,
                "username": cfg.user,
                "client_keys": [cfg.key_path],
                "known_hosts": None,
            }

            tunnel = await self._open_tunnel()
            if tunnel is not None:
                connect_kwargs["tunnel"] = tunnel

            try:
                conn = await asyncio.wait_for(
                    asyncssh.connect(**connect_kwargs),
                    timeout=cfg.command_timeout,
                )
            except (TimeoutError, OSError, asyncssh.Error):
                if tunnel is not None:
                    tunnel.close()
                raise

            self._tunnel = tunnel
            self._conn = conn
            return self._conn

    async def _close_conn(self) -> None:
        """Close the persistent connection and any tunnel it runs through."""
        if self._conn and not self._conn.is_closed():
            self._conn.close()
            await self._conn.wait_closed()
        self._conn = None
        if self._tunnel and not self._tunnel.is_closed():
            self._tunnel.close()
            await self._tunnel.wait_closed()
        self._tunnel = None

    async def _with_retry(
        self,
        func: Callable[[asyncssh.SSHClientConnection], Awaitable[T]],
        *,
        description: str,
    ) -> T:
        """Call `func` with a live connection, reconnecting once on failure.

        Every connection-level use of the transport (`run`, `spawn_detached`,
        the SFTP primitives) goes through this, so a stale connection always
        surfaces as `TransportError` — never a raw `asyncssh.Error`, `OSError`
        or `TimeoutError` leaking past the seam.
        """
        try:
            conn = await self._get_conn()
            return await func(conn)
        except (TimeoutError, OSError, asyncssh.Error) as first_exc:
            logger.debug(
                "SSH %s failed on first attempt, retrying: %s", description, first_exc
            )
            await self._close_conn()
            try:
                conn = await self._get_conn()
                return await func(conn)
            except (TimeoutError, OSError, asyncssh.Error) as retry_exc:
                msg = f"SSH {description} failed after reconnect"
                raise TransportError(msg) from retry_exc

    async def _run_ssh(
        self,
        cmd: str,
        *,
        timeout: float,  # noqa: ASYNC109 passed to asyncio.wait_for, not a context manager
    ) -> asyncssh.SSHCompletedProcess:
        """Run `cmd` over the persistent connection, reconnecting once on failure."""

        async def _run(
            conn: asyncssh.SSHClientConnection,
        ) -> asyncssh.SSHCompletedProcess:
            return await asyncio.wait_for(conn.run(cmd, check=False), timeout=timeout)

        return await self._with_retry(_run, description=f"command: {cmd}")

    async def run(
        self,
        cmd: str,
        *,
        cwd: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 passed to asyncio.wait_for, not a context manager
    ) -> CommandResult:
        full_cmd = f"cd {shlex.quote(cwd)} && {cmd}" if cwd else cmd
        resolved_timeout = (
            timeout if timeout is not None else self._config.command_timeout
        )
        result = await self._run_ssh(full_cmd, timeout=resolved_timeout)
        exit_status = result.exit_status if result.exit_status is not None else -1
        return CommandResult(
            exit_status=exit_status,
            stdout=_as_text(result.stdout),
            stderr=_as_text(result.stderr),
        )

    async def spawn_detached(self, script: str, *, cwd: str) -> None:
        # nohup - survives SSH channel close; & - runs in background;
        # /dev/null redirects - detach stdin/stdout/stderr so nothing blocks.
        cmd = (
            f"cd {shlex.quote(cwd)} && nohup bash {shlex.quote(script)} "
            "</dev/null >/dev/null 2>&1 &"
        )

        async def _spawn(conn: asyncssh.SSHClientConnection) -> None:
            proc_cm = conn.create_process(cmd)
            proc = await proc_cm.__aenter__()
            # From here the command line has been delivered and the detached
            # process is launched. A retry past this point would spawn it a
            # second time, so nothing below may propagate to _with_retry.
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except (TimeoutError, OSError, asyncssh.Error) as exc:
                logger.debug(
                    "spawn_detached wait failed (process is detached): %s", exc
                )
            finally:
                with contextlib.suppress(OSError, asyncssh.Error):
                    await proc_cm.__aexit__(None, None, None)

        await self._with_retry(_spawn, description="spawn_detached")

    async def write_file(
        self, path: str, content: str, *, executable: bool = False
    ) -> None:
        parent = str(PurePosixPath(path).parent)

        async def _write(conn: asyncssh.SSHClientConnection) -> None:
            async with conn.start_sftp_client() as sftp:
                try:
                    await sftp.makedirs(parent)
                except asyncssh.SFTPError as exc:
                    if exc.code != asyncssh.FX_FILE_ALREADY_EXISTS:
                        raise
                async with sftp.open(path, "w") as f:
                    await f.write(content)
                if executable:
                    await sftp.chmod(path, 0o755)

        await self._with_retry(_write, description="write_file")

    async def read_range(self, path: str, offset: int, limit: int) -> bytes:
        async def _read(conn: asyncssh.SSHClientConnection) -> bytes:
            try:
                async with (
                    conn.start_sftp_client() as sftp,
                    sftp.open(path, "rb") as f,
                ):
                    await f.seek(offset)
                    data = await f.read(limit)
            except asyncssh.SFTPNoSuchFile:
                return b""
            # Opened "rb", so a successful read always returns bytes.
            return cast("bytes", data)

        return await self._with_retry(_read, description="read_range")

    async def file_size(self, path: str) -> int | None:
        async def _stat(conn: asyncssh.SSHClientConnection) -> int | None:
            try:
                async with conn.start_sftp_client() as sftp:
                    attrs = await sftp.stat(path)
            except asyncssh.SFTPNoSuchFile:
                return None
            return attrs.size

        return await self._with_retry(_stat, description="file_size")

    async def kill_group(self, pid: int, signal: int) -> bool:
        cmd = f"kill -{signal} -- -$(ps -o pgid= -p {pid} | tr -d ' ')"
        result = await self._run_ssh(cmd, timeout=self._config.command_timeout)
        return result.exit_status == 0

    async def remove_tree(self, path: str) -> None:
        await self.run(f"rm -rf {shlex.quote(path)}")

    async def cancel_scheduler_jobs(self, workdir: str) -> None:
        cmd = (
            f"squeue --user={shlex.quote(self._config.user)} "
            f"--noheader --format='%i %Z' 2>/dev/null | "
            f"grep {shlex.quote(workdir)} | "
            f"awk '{{print $1}}' | "
            f"xargs -r scancel 2>/dev/null || true"
        )
        await self._run_ssh(cmd, timeout=self._config.command_timeout)

    async def probe(self) -> bool:
        try:
            result = await self._run_ssh("true", timeout=15)
        except (TransportError, TimeoutError, OSError, asyncssh.Error) as exc:
            logger.debug("SSH probe failed: %s", exc)
            return False
        return result.exit_status == 0
