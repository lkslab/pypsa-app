"""The abstract execution boundary every runner command runs through.

A `Transport` is the seam between backend orchestration (`ShellBackend`, built
on top of it) and where a command actually executes. Swapping the transport
swaps the target without touching orchestration code. `FakeTransport`
(`tests/support/fakes/transport.py`) swaps it again for tests that need neither a
real filesystem nor real processes.

Liveness, termination and release take `(job_id, workdir)` rather than a raw
pid. The microVM transport resolves a run to a named VM that never maps
onto a host pid at all, while `ProcessTransport` still reads the pid the
wrapper wrote into the run's control directory and signals the process group
it names. `read_pid` is the one piece of that lookup every transport shares,
so it is concrete here, built only from the file primitives every transport
already implements.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

from runner import control

if TYPE_CHECKING:
    from runner.models import JobCreate, UsageSample, ViewRootStatus


@dataclass(frozen=True)
class VmHealth:
    """What a microVM transport reports of its guest image, sizing and host."""

    kvm_available: bool
    image_digest: str | None
    vm_cpus: int
    vm_memory_mib: int
    max_vms: int
    host_memory_mib: int
    view_roots: list[ViewRootStatus]


@dataclass(frozen=True)
class CommandResult:
    """The outcome of a `Transport.run` call, exit status plus captured output."""

    exit_status: int
    stdout: str
    stderr: str


class Transport(ABC):
    """Where a command runs and files live.

    Every method is async. `TransportError` is reserved for connection,
    timeout or remote failures. A command that ran and exited non-zero comes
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
        self,
        path: str,
        content: str,
        *,
        executable: bool = False,
        private: bool = False,
    ) -> None:
        """Write `content` to `path`, creating parent directories as needed.

        `private` makes the file mode 0600, readable by its owner only.
        """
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
    async def age(self, path: str) -> float | None:
        """Seconds since `path` was last modified, by the transport's own clock.

        `None` when it does not exist. The clock is the transport's so that a
        remote host's skew never reads as a stale heartbeat.
        """
        ...

    @abstractmethod
    async def is_alive(self, job_id: str, workdir: str) -> bool:
        """Whether this run will still start or is still going."""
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

        A no-op for `ProcessTransport`. Idempotent.
        """
        ...

    @abstractmethod
    async def remove_tree(self, path: str) -> None:
        """Recursively remove `path`."""
        ...

    @abstractmethod
    async def probe(self) -> str | None:
        """Check the transport is reachable and healthy. Never raises.

        `None` when healthy, else the failing step's text.
        """
        ...

    async def usage(
        self,
        job_id: str,  # noqa: ARG002 the default reports nothing
        workdir: str,  # noqa: ARG002 as above
        *,
        final: bool = False,  # noqa: ARG002 as above
    ) -> list[UsageSample]:
        """This run's cumulative consumption, `[]` for a transport that meters none.

        `final` marks the poll after the run ended, for transports whose figures
        settle late.
        """
        return []

    def vm_health(self) -> VmHealth | None:
        """The `VmHealth` a VM transport reports, `None` for one without VMs."""
        return None

    async def target_path(self, path: str) -> str:
        """`path`, a hub-side or `~`-rooted path, as the target's shell sees it.

        Identity by default, a mirroring transport maps it onto its mirror.
        """
        return path

    async def stage(self, job_id: str, workdir: str, spec: JobCreate) -> None:  # noqa: B027 deliberately concrete, see `start`
        """Put whatever this run needs on the target before its wrapper is written.

        A no-op by default.
        """

    async def start(self) -> None:  # noqa: B027 deliberately concrete, most transports need no startup
        """Prepare whatever this transport needs before it runs anything.

        A no-op by default, the microVM transport reattaches its VMs here.
        """

    async def stop(self) -> None:  # noqa: B027 deliberately concrete, see `start`
        """Release whatever `start` acquired, a no-op by default."""

    async def read_pid(self, job_id: str, workdir: str) -> int | None:
        """The pid the wrapper wrote for this run, or `None` before it has.

        Built only from `file_size`/`read_range`, so every transport gets it
        for free. A transport whose runs never map onto a host pid (the
        microVM one) does not need it and never calls it.
        """
        path = str(control.control_file(workdir, job_id, control.PID_FILE))
        size = await self.file_size(path)
        if size is None:
            return None
        data = await self.read_range(path, 0, size)
        text = data.decode("utf-8", errors="replace").strip()
        return int(text) if text else None
