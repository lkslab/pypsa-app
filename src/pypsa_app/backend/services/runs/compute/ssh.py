"""`SshSession`: one ControlMaster ssh connection to a slurm-ssh backend's
login node, over the system `ssh`/`rsync` binaries via `run_command`.

`services/runs/compute/slurm_ssh.py` owns one of these per backend and
drives it for control-file polling, byte-range tailing, and pushing or
pulling the workdir. Nothing here knows about jobs or workdirs. Fields the
spec leaves unset (`user`, `key_path`, `known_hosts`) are left to ssh's own
config and default known_hosts.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import shlex
from typing import TYPE_CHECKING

from pypsa_app.backend.process.command import (
    CommandError,
    CommandTimeoutError,
    run_command,
)
from pypsa_app.backend.services.runs.compute import ComputeError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pypsa_app.backend.process.command import CommandResult
    from pypsa_app.backend.services.runs.backends_file import SlurmSshBackendSpec

__all__ = ["SshSession"]

logger = logging.getLogger(__name__)

DEFAULT_RUN_TIMEOUT = 60.0
PROBE_TIMEOUT = 15.0

# ssh's own exit code for a transport failure (a refused host key, an
# unreachable host, a dead ControlMaster socket) rather than a remote
# command's own exit status.
SSH_TRANSPORT_FAILURE_EXIT = 255


class SshSession:
    """A ControlMaster ssh session to one `SlurmSshBackendSpec` target.

    `control_dir` holds the ControlMaster socket. It is created on
    construction so the first `run` always has somewhere to put it.
    """

    def __init__(self, spec: SlurmSshBackendSpec, control_dir: Path) -> None:
        self._spec = spec
        self._control_dir = control_dir
        self._control_dir.mkdir(parents=True, exist_ok=True)

    @property
    def target(self) -> str:
        if self._spec.user is None:
            return self._spec.host
        return f"{self._spec.user}@{self._spec.host}"

    def ssh_options(self) -> list[str]:
        options = ["-o", "BatchMode=yes"]
        if self._spec.known_hosts is not None:
            options += [
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                f"UserKnownHostsFile={self._spec.known_hosts}",
            ]
        if self._spec.key_path is not None:
            options += ["-i", self._spec.key_path]
        return [
            *options,
            "-o",
            "ControlMaster=auto",
            # Not a fixed `mux` name, and not `%C` (ssh's own 40-hex-char
            # hash of host/user/port) either: `ControlPersist=600` keeps the
            # ControlMaster alive well after this process rebuilds the spec
            # from `BACKENDS_FILE`, so a socket name keyed only on the
            # backend's name would let an edited `host`/`user` under an
            # unchanged name mux over a surviving master onto the wrong
            # target, and one keyed on `control_dir` (which no longer
            # carries the name either, to keep the path short) would collide
            # two differently-named specs that happen to share a control
            # root. `_mux_key` folds both name and target into one short
            # digest so the socket name carries the backend's whole
            # identity while staying inside macOS's 104-byte sun_path
            # budget: a ~49-char per-user tempdir, `pypsa-app-ssh-<uid>/`
            # (~19), `m` + 12 hex chars (13) and ssh's own `.<16 random>`
            # temp suffix while binding (17) total ~98 of 103.
            "-o",
            f"ControlPath={self._control_dir}/{self._mux_name()}",
            "-o",
            "ControlPersist=600",
        ]

    def _mux_name(self) -> str:
        """`m` + the first 12 hex characters of `sha256("name:target")`.

        Keying on the backend's name as well as its target means a renamed
        or retargeted spec never reuses a stale master's socket path.
        """
        digest = hashlib.sha256(f"{self._spec.name}:{self.target}".encode())
        return f"m{digest.hexdigest()[:12]}"

    def _invoke(
        self, argv: Sequence[str], *, timeout: float, check: bool = True
    ) -> CommandResult:
        """Run `argv` in `control_dir`, mapping transport failures.

        A timeout raises `ComputeError(504, ...)`. Any other failed
        invocation raises `ComputeError(503, ...)` when `check`, else comes
        back as a normal non-zero `CommandResult`.
        """
        try:
            return run_command(
                argv, cwd=self._control_dir, timeout=timeout, check=check
            )
        except CommandTimeoutError as exc:
            raise ComputeError(504, str(exc)) from exc
        except CommandError as exc:
            raise ComputeError(503, str(exc)) from exc

    def run(
        self,
        command: str,
        *,
        timeout: float = DEFAULT_RUN_TIMEOUT,
        check: bool = True,
    ) -> CommandResult:
        """Run `command` on the target through ssh. See `_invoke`."""
        return self._invoke(
            ["ssh", *self.ssh_options(), self.target, command],
            timeout=timeout,
            check=check,
        )

    def file_size(self, path: str) -> int | None:
        """The remote file's size in bytes, or `None` if it does not exist.

        Raises `ComputeError(503, ...)` for an ssh transport failure (exit
        255, e.g. a refused host key, an unreachable host, a dead
        ControlMaster socket) rather than reporting it as a missing file.
        """
        result = self.run(f"stat -c %s {shlex.quote(path)}", check=False)
        if result.returncode == SSH_TRANSPORT_FAILURE_EXIT:
            raise ComputeError(503, result.stderr.strip())
        if not result.ok:
            return None
        return int(result.stdout.strip())

    def read_range(self, path: str, offset: int, limit: int) -> bytes:
        """`limit` bytes of the remote file starting at `offset`.

        Byte-exact regardless of multi-byte content. A missing file, or an
        offset past its end, yields `b""`. Raises `ComputeError(503, ...)`
        for an ssh transport failure (exit 255), same as `file_size`.
        """
        command = (
            f"tail -c +{offset + 1} {shlex.quote(path)} 2>/dev/null "
            f"| head -c {limit} | base64 -w0"
        )
        result = self.run(command, check=False)
        if result.returncode == SSH_TRANSPORT_FAILURE_EXIT:
            raise ComputeError(503, result.stderr.strip())
        encoded = result.stdout.strip()
        if not result.ok or not encoded:
            return b""
        return base64.b64decode(encoded)

    def rsync(self, args: list[str], *, timeout: float) -> CommandResult:
        """Run `rsync` over this session's ssh transport. See `_invoke`."""
        return self._invoke(
            ["rsync", "-e", shlex.join(["ssh", *self.ssh_options()]), *args],
            timeout=timeout,
        )

    def probe(self) -> bool:
        """Whether the target answers at all. Never raises."""
        try:
            return self.run("true", timeout=PROBE_TIMEOUT, check=False).returncode == 0
        except ComputeError:
            logger.debug("ssh probe to %s failed", self.target, exc_info=True)
            return False
