"""`SshSession`: one ControlMaster ssh connection to a slurm-ssh backend's
login node, over the system `ssh`/`rsync` binaries via `run_command`.

`services/runs/compute/slurm_ssh.py` (#120, next) owns one of these per
backend and drives it for control-file polling, byte-range tailing and
pushing/pulling the workdir; nothing here knows about jobs or workdirs.
"""

from __future__ import annotations

import base64
import shlex
from typing import TYPE_CHECKING

from pypsa_app.backend.process.command import (
    CommandError,
    CommandTimeoutError,
    run_command,
)
from pypsa_app.backend.services.runs.compute import ComputeError

if TYPE_CHECKING:
    from pathlib import Path

    from pypsa_app.backend.process.command import CommandResult
    from pypsa_app.backend.services.runs.backends_file import SlurmSshBackendSpec

__all__ = ["SshSession"]

DEFAULT_RUN_TIMEOUT = 60.0
PROBE_TIMEOUT = 15.0


class SshSession:
    """A ControlMaster ssh session to one `SlurmSshBackendSpec` target.

    `control_dir` holds the ControlMaster socket; it is created on
    construction so the first `run` always has somewhere to put it.
    """

    def __init__(self, spec: SlurmSshBackendSpec, control_dir: Path) -> None:
        self._spec = spec
        self._control_dir = control_dir
        self._control_dir.mkdir(parents=True, exist_ok=True)

    @property
    def target(self) -> str:
        return f"{self._spec.user}@{self._spec.host}"

    def ssh_options(self) -> list[str]:
        return [
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            f"UserKnownHostsFile={self._spec.known_hosts}",
            "-i",
            self._spec.key_path,
            "-o",
            "ControlMaster=auto",
            "-o",
            f"ControlPath={self._control_dir}/%C",
            "-o",
            "ControlPersist=600",
        ]

    def run(
        self,
        command: str,
        *,
        timeout: float = DEFAULT_RUN_TIMEOUT,
        check: bool = True,
    ) -> CommandResult:
        """Run `command` on the target through ssh.

        A timeout raises `ComputeError(504, ...)`; any other failed ssh
        invocation (exit 255 covers a refused host key and an unreachable
        host) raises `ComputeError(503, ...)` when `check`, else comes back
        as a normal non-zero `CommandResult`.
        """
        try:
            return run_command(
                ["ssh", *self.ssh_options(), self.target, command],
                cwd=self._control_dir,
                timeout=timeout,
                check=check,
            )
        except CommandTimeoutError as exc:
            raise ComputeError(504, str(exc)) from exc
        except CommandError as exc:
            raise ComputeError(503, str(exc)) from exc

    def file_size(self, path: str) -> int | None:
        """The remote file's size in bytes, or `None` if it does not exist."""
        result = self.run(f"stat -c %s {shlex.quote(path)}", check=False)
        if not result.ok:
            return None
        try:
            return int(result.stdout.strip())
        except ValueError:
            return None

    def read_range(self, path: str, offset: int, limit: int) -> bytes:
        """`limit` bytes of the remote file starting at `offset`.

        Byte-exact regardless of multi-byte content. A missing file, or an
        offset past its end, yields `b""`.
        """
        command = (
            f"tail -c +{offset + 1} {shlex.quote(path)} 2>/dev/null "
            f"| head -c {limit} | base64 -w0"
        )
        result = self.run(command, check=False)
        encoded = result.stdout.strip()
        if not result.ok or not encoded:
            return b""
        return base64.b64decode(encoded)

    def rsync(self, args: list[str], *, timeout: float) -> CommandResult:
        """Run `rsync` over this session's ssh transport."""
        try:
            return run_command(
                ["rsync", "-e", shlex.join(["ssh", *self.ssh_options()]), *args],
                cwd=self._control_dir,
                timeout=timeout,
            )
        except CommandTimeoutError as exc:
            raise ComputeError(504, str(exc)) from exc
        except CommandError as exc:
            raise ComputeError(503, str(exc)) from exc

    def probe(self) -> bool:
        """Whether the target answers at all. Never raises."""
        return self.run("true", timeout=PROBE_TIMEOUT, check=False).returncode == 0
