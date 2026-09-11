"""`LocalComputeBackend`: `ComputeBackend` over an in-process `ShellBackend`.

`ShellBackend`'s methods are async; the run flow is a synchronous Prefect
flow polling in a loop, so this hides that async surface behind one private
event loop rather than an `asyncio.run` per call, which would tear down and
rebuild the loop (and, for a real transport, whatever it holds open) on
every single method call.

The only module under `pypsa_app` allowed to import `snakedispatch.backend`,
`snakedispatch.transports` or `snakedispatch.config` (`test_layering.py`'s
`test_launcher_internals_are_confined_to_the_local_adapter`) — everywhere
else reaches the launcher only through the `ComputeBackend` seam.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from typing import TYPE_CHECKING

from pypsa_app.backend.services.compute import (
    ComputeError,
    JobNotFoundError,
    validate_workdir,
)
from pypsa_app.backend.settings import settings
from snakedispatch.backend import JobNotFoundError as LauncherJobNotFoundError
from snakedispatch.backend import LaunchError, ShellBackend
from snakedispatch.config import LauncherConfig
from snakedispatch.transport import TransportError
from snakedispatch.transports.local import LocalTransport

if TYPE_CHECKING:
    from collections.abc import Iterator

    from snakedispatch.control import Stream
    from snakedispatch.models import JobCreate, JobStatusResponse, TailResponse

__all__ = ["LocalComputeBackend"]


@contextmanager
def _map_errors() -> Iterator[None]:
    """Translate the launcher's own exceptions to `ComputeError` subclasses."""
    try:
        yield
    except LauncherJobNotFoundError as exc:
        raise JobNotFoundError(404, str(exc)) from exc
    except LaunchError as exc:
        raise ComputeError(500, str(exc)) from exc
    except TransportError as exc:
        raise ComputeError(503, str(exc)) from exc
    except ValueError as exc:
        raise ComputeError(422, str(exc)) from exc


class LocalComputeBackend:
    """`ComputeBackend` over a `ShellBackend` running in this process.

    Owns one private `asyncio` event loop for the lifetime of the instance,
    running every `ShellBackend` coroutine on it with `run_until_complete`.
    """

    def __init__(self, shell: ShellBackend) -> None:
        self._shell = shell
        self._loop = asyncio.new_event_loop()

    @classmethod
    def from_settings(cls) -> LocalComputeBackend:
        """Build over a `LocalTransport`, configured from the app's own settings."""
        config = LauncherConfig(pixi_path=settings.pixi_path)
        return cls(ShellBackend(LocalTransport(), config))

    def create(self, job_id: str, spec: JobCreate) -> JobStatusResponse:
        with _map_errors():
            status, _created = self._loop.run_until_complete(
                self._shell.create(job_id, spec)
            )
        return status

    def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        with _map_errors():
            validate_workdir(workdir)
            return self._loop.run_until_complete(self._shell.status(job_id, workdir))

    def tail(
        self,
        job_id: str,
        workdir: str,
        stream: Stream,
        offset: int,
        limit: int = 65536,
    ) -> TailResponse:
        with _map_errors():
            validate_workdir(workdir)
            return self._loop.run_until_complete(
                self._shell.tail(job_id, workdir, stream, offset, limit)
            )

    def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        with _map_errors():
            validate_workdir(workdir)
            return self._loop.run_until_complete(self._shell.cancel(job_id, workdir))

    def delete(self, job_id: str, workdir: str) -> None:
        with _map_errors():
            validate_workdir(workdir)
            self._loop.run_until_complete(self._shell.delete(job_id, workdir))

    def health(self) -> bool:
        """Always reachable: the launcher is this same process."""
        return True
