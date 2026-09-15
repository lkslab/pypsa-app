"""The abstract execution boundary every launcher command runs through.

A `Transport` is the seam between backend orchestration (`ShellBackend`, built
on top of it) and where a command actually executes, the local machine or a
remote HPC head node over SSH. Swapping the transport swaps the target
without touching orchestration code. `FakeTransport`
(`tests/snakedispatch/fakes.py`) swaps it again for tests that need neither a
real filesystem nor real processes.

Liveness, termination and release take `(job_id, workdir)` rather than a raw
pid: a microVM transport (a later phase) resolves a run to a named sandbox
that never maps onto a host pid at all, while `ProcessTransport` and
`SSHTransport` still read the pid the wrapper wrote into the run's control
directory and signal the process group it names. `read_pid` is the one piece
of that lookup every transport shares, so it is concrete here, built only
from the file primitives every transport already implements.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from snakedispatch import control


@dataclass(frozen=True)
class CommandResult:
    """The outcome of a `Transport.run` call, exit status plus captured output."""

    exit_status: int
    stdout: str
    stderr: str


class TransportError(RuntimeError):
    """A transport-level failure, connection, timeout, or remote-side error.

    Never raised for a command that ran and exited non-zero, that outcome is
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
    """Where a command runs and files live, the local machine or over SSH.

    Every method is async. `TransportError` is reserved for connection,
    timeout or remote failures. A command that ran and exited non-zero comes
    back as a `CommandResult`, never an exception.
    """

    # Overridden by the microVM transport's `start()`, once it has actually
    # resolved and started the guest image; every other transport reports
    # both as `None` (see `snakedispatch.models.HealthResponse`).
    image_digest: str | None = None
    kvm_available: bool | None = None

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
    async def spawn_detached(
        self,
        script: str,
        *,
        job_id: str,
        workdir: str,
        max_duration: float | None = None,
    ) -> None:
        """Launch `script` in its own session, no stdio attached, return at once."""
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
    async def list_dir(self, path: str) -> list[str]:
        """Names of `path`'s direct children, or `[]` if it does not exist."""
        ...

    @abstractmethod
    async def is_alive(self, job_id: str, workdir: str) -> bool:
        """Whether this run's process (or sandbox) is still executing."""
        ...

    @abstractmethod
    async def terminate(
        self, job_id: str, workdir: str, *, force: bool = False
    ) -> bool:
        """Stop this run, `SIGKILL`-equivalent when `force`.

        Returns `False` when there was nothing left to terminate.
        """
        ...

    @abstractmethod
    async def release(self, job_id: str, workdir: str) -> None:
        """Free whatever execution resource this run held once it has exited.

        A no-op for `ProcessTransport` and `SSHTransport`; idempotent.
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

    async def start(self) -> None:  # noqa: B027 deliberately concrete, not abstract: most transports need no startup
        """Prepare whatever this transport needs before it runs anything.

        A no-op by default; the microVM transport resolves and loads its
        guest image here.
        """

    async def stop(self) -> None:  # noqa: B027 deliberately concrete, see `start`
        """Release whatever `start` acquired. A no-op by default."""

    async def read_pid(self, job_id: str, workdir: str) -> int | None:
        """The pid the wrapper wrote for this run, or `None` before it has.

        Built only from `file_size`/`read_range`, so every transport gets it
        for free; a transport whose runs never map onto a host pid (the
        microVM one) does not need it and never calls it.
        """
        path = str(control.control_file(workdir, job_id, control.PID_FILE))
        size = await self.file_size(path)
        if size is None:
            return None
        data = await self.read_range(path, 0, size)
        text = data.decode("utf-8", errors="replace").strip()
        return int(text) if text else None
