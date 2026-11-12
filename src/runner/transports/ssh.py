"""`SshSession`: one ControlMaster ssh connection to a slurm-ssh login node."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import os
import shlex
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from runner.errors import TransportError
from runner.transport import CommandResult

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = [
    "DEFAULT_RUN_TIMEOUT",
    "PROBE_TIMEOUT",
    "SSH_TRANSPORT_FAILURE_EXIT",
    "SshSession",
    "SshTarget",
    "ssh_control_root",
]

DEFAULT_RUN_TIMEOUT = 60.0
PROBE_TIMEOUT = 15.0

# ssh's own exit code for a connection failure, not the remote command's.
SSH_TRANSPORT_FAILURE_EXIT = 255


@dataclass(frozen=True)
class SshTarget:
    """Where an `SshSession` connects. `name` is the backend's name."""

    name: str
    host: str
    user: str | None = None
    key_path: str | None = None
    known_hosts: str | None = None

    @property
    def login(self) -> str:
        if self.user is None:
            return self.host
        return f"{self.user}@{self.host}"


def ssh_control_root() -> Path:
    """Per-uid parent of every backend's ControlMaster socket directory.

    Checked with `lstat` after `mkdir`, refusing a planted symlink or foreign owner.
    """
    root = Path(tempfile.gettempdir()) / f"pypsa-app-ssh-{os.getuid()}"
    try:
        root.mkdir(mode=0o700, exist_ok=True)
    except FileExistsError as exc:
        msg = f"refusing ssh control root {root}: {exc}"
        raise TransportError(msg) from exc
    st = os.lstat(root)
    if not stat.S_ISDIR(st.st_mode):
        msg = f"refusing ssh control root {root}: not a directory"
        raise TransportError(msg)
    if st.st_uid != os.getuid():
        msg = f"refusing ssh control root {root}: owned by uid {st.st_uid}"
        raise TransportError(msg)
    return root


async def _reap(proc: asyncio.subprocess.Process) -> None:
    """Kill `proc` and wait for it to exit."""
    with contextlib.suppress(ProcessLookupError):
        proc.kill()
    await proc.wait()


class SshSession:
    """A ControlMaster ssh session to one `SshTarget`, socket kept in `control_dir`."""

    def __init__(self, target: SshTarget, control_dir: Path) -> None:
        self.target = target
        self._control_dir = control_dir
        self._control_dir.mkdir(parents=True, exist_ok=True)

    def ssh_options(self) -> list[str]:
        options = ["-o", "BatchMode=yes"]
        if self.target.known_hosts is not None:
            options += [
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                f"UserKnownHostsFile={self.target.known_hosts}",
            ]
        if self.target.key_path is not None:
            options += ["-i", self.target.key_path]
        return [
            *options,
            "-o",
            "ControlMaster=auto",
            # The socket name digests name and login so an edited target never
            # muxes over a surviving master, and stays under macOS's 104-byte sun_path.
            "-o",
            f"ControlPath={self._control_dir}/{self._mux_name()}",
            "-o",
            "ControlPersist=600",
        ]

    def _mux_name(self) -> str:
        """`m` plus 12 hex characters of `sha256(name:login)`."""
        digest = hashlib.sha256(f"{self.target.name}:{self.target.login}".encode())
        return f"m{digest.hexdigest()[:12]}"

    async def _invoke(
        self,
        argv: Sequence[str],
        *,
        timeout: float,  # noqa: ASYNC109 passed to asyncio.wait_for
        check: bool = True,
        stdin: bytes | None = None,
    ) -> CommandResult:
        """Run `argv` in `control_dir`, raising `TransportError` on 255 or timeout."""
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=self._control_dir,
                stdin=asyncio.subprocess.PIPE
                if stdin is not None
                else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            msg = f"cannot start {argv[0]}: {exc}"
            raise TransportError(msg) from exc
        try:
            out, err = await asyncio.wait_for(proc.communicate(stdin), timeout)
        except TimeoutError as exc:
            await _reap(proc)
            msg = f"{argv[0]} timed out after {timeout}s"
            raise TransportError(msg) from exc
        except BaseException:
            # An outer cancellation must not leave the ssh or rsync child running.
            await asyncio.shield(_reap(proc))
            raise
        result = CommandResult(
            exit_status=proc.returncode if proc.returncode is not None else -1,
            stdout=out.decode(errors="replace"),
            stderr=err.decode(errors="replace"),
        )
        if result.exit_status == SSH_TRANSPORT_FAILURE_EXIT or (
            check and result.exit_status != 0
        ):
            raise TransportError(
                result.stderr.strip() or f"{argv[0]} failed (exit {result.exit_status})"
            )
        return result

    async def run(
        self,
        command: str,
        *,
        timeout: float = DEFAULT_RUN_TIMEOUT,  # noqa: ASYNC109 passed to asyncio.wait_for
        check: bool = True,
        stdin: bytes | None = None,
    ) -> CommandResult:
        """Run `command` on the target through ssh. See `_invoke`."""
        return await self._invoke(
            ["ssh", *self.ssh_options(), self.target.login, command],
            timeout=timeout,
            check=check,
            stdin=stdin,
        )

    async def file_size(self, path: str) -> int | None:
        """The remote regular file's size in bytes, `None` if absent or not a file."""
        quoted = shlex.quote(path)
        result = await self.run(f"[ -f {quoted} ] && stat -c %s {quoted}", check=False)
        if result.exit_status != 0:
            return None
        return int(result.stdout.strip())

    async def read_range(self, path: str, offset: int, limit: int) -> bytes:
        """`limit` bytes of the remote file from `offset`, `b""` if absent."""
        command = (
            f"tail -c +{offset + 1} {shlex.quote(path)} 2>/dev/null "
            f"| head -c {limit} | base64 -w0"
        )
        result = await self.run(command, check=False)
        encoded = result.stdout.strip()
        if result.exit_status != 0 or not encoded:
            return b""
        return base64.b64decode(encoded)

    async def rsync(
        self,
        args: Sequence[str],
        *,
        timeout: float,  # noqa: ASYNC109 passed to asyncio.wait_for
        check: bool = True,
    ) -> CommandResult:
        """Run `rsync` over this session's ssh transport. See `_invoke`."""
        return await self._invoke(
            ["rsync", "-e", shlex.join(["ssh", *self.ssh_options()]), *args],
            timeout=timeout,
            check=check,
        )
