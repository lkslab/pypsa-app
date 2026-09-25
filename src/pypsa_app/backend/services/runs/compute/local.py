"""`LocalComputeBackend`: `ComputeBackend` over an in-process `ShellBackend`.

`ShellBackend` runs over a `ProcessTransport` here; its methods are async,
and the run flow is a synchronous Prefect flow polling in a loop, so this
hides that async surface behind one private event loop rather than an
`asyncio.run` per call, which would tear down and rebuild the loop (and, for
a real transport, whatever it holds open) on every single method call.

The only module under `pypsa_app` allowed to import `snakedispatch.backend`,
`snakedispatch.transports` or `snakedispatch.config` (`test_layering.py`'s
`test_launcher_internals_are_confined_to_the_local_adapter`) — everywhere
else reaches the launcher only through the `ComputeBackend` seam.
"""

from __future__ import annotations

import asyncio
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING

from pypsa_app.backend.services.projects.workdir import snakemake_cache_dir
from pypsa_app.backend.services.runs.compute import (
    CollectResult,
    ComputeError,
    JobNotFoundError,
    validate_workdir,
)
from pypsa_app.backend.settings import settings
from snakedispatch.backend import JobNotFoundError as LauncherJobNotFoundError
from snakedispatch.backend import LaunchError, ShellBackend, WorkdirBusyError
from snakedispatch.config import LauncherConfig
from snakedispatch.control import validate_job_id
from snakedispatch.transport import TransportError
from snakedispatch.transports.process import ProcessTransport

if TYPE_CHECKING:
    from collections.abc import Iterator

    from snakedispatch.control import Stream
    from snakedispatch.models import (
        HealthResponse,
        JobCreate,
        JobStatusResponse,
        TailResponse,
    )

__all__ = ["LocalComputeBackend"]


def _validate_job_id(job_id: str) -> None:
    """`validate_job_id`, mapped to `ComputeError` so a bad job id never
    even reaches the launcher.
    """
    try:
        validate_job_id(job_id)
    except ValueError as exc:
        raise ComputeError(422, str(exc)) from exc


def _validate_workdir(workdir: str) -> None:
    """`validate_workdir`, mapped to `ComputeError` so a bad workdir never
    even reaches the launcher.
    """
    try:
        validate_workdir(workdir)
    except ValueError as exc:
        raise ComputeError(422, str(exc)) from exc


@contextmanager
def _map_errors() -> Iterator[None]:
    """Translate the launcher's own exceptions to `ComputeError` subclasses.

    `job_id`/`workdir` are validated client-side before this is ever entered
    (`_validate_job_id`, `_validate_workdir`), so a `ValueError` reaching
    here was never one of those checks — it is a launcher-side failure (a
    corrupt control file: a partially written `exitcode` or `pid`, a
    truncated `git.json`), the same class of bug `snakedispatch/routes.py`
    leaves to its own default 500 rather than misreporting as a 422 client
    error. `WorkdirBusyError` -> 409 mirrors `routes.py`'s own mapping for
    the HTTP adapter, so a live sibling run reports the same client-facing
    reason in local mode instead of escaping as an unmapped `RuntimeError`.
    """
    try:
        yield
    except LauncherJobNotFoundError as exc:
        raise JobNotFoundError(404, str(exc)) from exc
    except LaunchError as exc:
        raise ComputeError(500, str(exc)) from exc
    except WorkdirBusyError as exc:
        raise ComputeError(409, str(exc)) from exc
    except TransportError as exc:
        raise ComputeError(503, str(exc)) from exc
    except ValueError as exc:
        raise ComputeError(500, str(exc)) from exc


class LocalComputeBackend:
    """`ComputeBackend` over a `ShellBackend` running in this process.

    Owns one private `asyncio` event loop for the lifetime of the instance,
    running every `ShellBackend` coroutine on it with `run_until_complete`.
    One instance is shared across every request in local mode (the registry
    hands out the same object), and `run_until_complete` raises if called
    again while the loop is already running one call — so a `threading.Lock`
    serializes every method onto the loop, one call at a time, rather than
    letting two overlapping requests from FastAPI's threadpool crash.
    """

    def __init__(self, shell: ShellBackend) -> None:
        self._shell = shell
        self._loop = asyncio.new_event_loop()
        self._lock = threading.Lock()

    @classmethod
    def from_settings(cls) -> LocalComputeBackend:
        """Build over a `ProcessTransport`, configured from the app's own settings.

        `local_runtime` is pinned to `unsafe-process`: local mode has always
        run workflows unsandboxed on this machine, and the launcher's own
        default (`disabled`) would otherwise refuse every local run outright.
        `cache_dir` is launcher-wide, so every local run, a registered
        directory's included, shares the app-wide between-workflow cache.
        """
        config = LauncherConfig(
            local_runtime="unsafe-process",
            pixi_path=settings.pixi_path,
            cache_dir=str(snakemake_cache_dir()),
        )
        return cls(ShellBackend(ProcessTransport(), config))

    def create(self, job_id: str, spec: JobCreate) -> JobStatusResponse:
        _validate_job_id(job_id)
        with self._lock, _map_errors():
            status, _created = self._loop.run_until_complete(
                self._shell.create(job_id, spec)
            )
        return status

    def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        _validate_workdir(workdir)
        with self._lock, _map_errors():
            return self._loop.run_until_complete(self._shell.status(job_id, workdir))

    def tail(
        self,
        job_id: str,
        workdir: str,
        stream: Stream,
        offset: int,
        limit: int = 65536,
    ) -> TailResponse:
        _validate_workdir(workdir)
        with self._lock, _map_errors():
            return self._loop.run_until_complete(
                self._shell.tail(job_id, workdir, stream, offset, limit)
            )

    def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        _validate_workdir(workdir)
        with self._lock, _map_errors():
            return self._loop.run_until_complete(self._shell.cancel(job_id, workdir))

    def delete(self, job_id: str, workdir: str) -> None:
        _validate_workdir(workdir)
        with self._lock, _map_errors():
            self._loop.run_until_complete(self._shell.delete(job_id, workdir))

    def health(self) -> HealthResponse | None:
        """The launcher's own health payload, always reachable in-process."""
        with self._lock:
            return self._loop.run_until_complete(self._shell.health())

    def collect(
        self,
        job_id: str,  # noqa: ARG002 matches ComputeBackend interface
        workdir: str,  # noqa: ARG002 matches ComputeBackend interface
        pull: list[str] | None,  # noqa: ARG002 matches ComputeBackend interface
    ) -> CollectResult:
        """A local run already executes at the hub, nothing to pull."""
        return CollectResult()
