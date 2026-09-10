"""The abstract execution boundary every launcher command runs through.

A `Transport` is the seam between backend orchestration (`ShellBackend`, built
on top of it) and where a command actually executes: the local machine or a
remote HPC head node over SSH. Swapping the transport swaps the target
without touching orchestration code. `FakeTransport`
(`tests/snakedispatch/fakes.py`) swaps it again for tests that need neither a
real filesystem nor real processes.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class CommandResult:
    """The outcome of a `Transport.run` call: exit status plus captured output."""

    exit_status: int
    stdout: str
    stderr: str


class TransportError(RuntimeError):
    """A transport-level failure: connection, timeout, or remote-side error.

    Never raised for a command that ran and exited non-zero — that outcome is
    a `CommandResult` with a nonzero `exit_status`, not an exception.
    """


@dataclass(frozen=True)
class SSHConfig:
    """Connection parameters for `SSHTransport`.

    The SlurmSSH backend config converts to this at construction time, so the
    transport itself never depends on pydantic.
    """

    host: str
    user: str
    key_path: str = "~/.ssh/id_rsa"
    proxy_jump: str | None = None
    command_timeout: float = 120.0


class Transport(ABC):
    """Where a command runs and files live: the local machine or over SSH.

    Every method is async. `TransportError` is reserved for connection,
    timeout or remote failures; a command that ran and exited non-zero comes
    back as a `CommandResult`, never an exception.
    """

    @abstractmethod
    async def run(
        self,
        cmd: str,
        *,
        cwd: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 implementations pass this to asyncio.wait_for
    ) -> CommandResult:
        """Run `cmd` and capture its exit status, stdout and stderr."""
        ...

    @abstractmethod
    async def spawn_detached(self, script: str, *, cwd: str) -> None:
        """Launch `script` in its own session, no stdio attached; return at once."""
        ...

    @abstractmethod
    async def write_file(
        self, path: str, content: str, *, executable: bool = False
    ) -> None:
        """Write `content` to `path`, creating parent directories as needed."""
        ...

    @abstractmethod
    async def read_range(self, path: str, offset: int, limit: int) -> bytes:
        """Read up to `limit` bytes starting at `offset`.

        Returns `b""` when the file is missing or `offset` is past its end.
        """
        ...

    @abstractmethod
    async def file_size(self, path: str) -> int | None:
        """Return the size of `path` in bytes, or `None` if it does not exist."""
        ...

    @abstractmethod
    async def kill_group(self, pid: int, signal: int) -> bool:
        """Send `signal` to the process group led by `pid`.

        Returns `False` when the process is already gone.
        """
        ...

    @abstractmethod
    async def remove_tree(self, path: str) -> None:
        """Recursively remove `path`."""
        ...

    @abstractmethod
    async def cancel_scheduler_jobs(self, workdir: str) -> None:
        """Cancel any scheduler jobs (e.g. SLURM) launched from `workdir`.

        A no-op for transports with no external scheduler.
        """
        ...

    @abstractmethod
    async def probe(self) -> bool:
        """Check whether the transport is reachable and healthy. Never raises."""
        ...
