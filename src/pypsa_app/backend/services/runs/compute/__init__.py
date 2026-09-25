"""`ComputeBackend`: the seam between run orchestration and where a job runs.

The protocol's vocabulary is the launcher's own pydantic models
(`JobCreate`, `JobStatusResponse`, `TailResponse`) and its `Stream` literal,
so a caller (the run flow, later phases) speaks one language regardless of
which adapter answers: `services/runs/compute/local.py`'s `LocalComputeBackend`
wraps `snakedispatch.backend.ShellBackend` over `ProcessTransport` in-process
for local mode, `services/runs/compute/http.py`'s `HttpComputeBackend` speaks the
launcher's six HTTP routes for server mode. `compute_backend_for` is the one
place a `SnakedispatchBackend` row becomes one or the other.
"""

from __future__ import annotations

from pathlib import PurePath
from typing import TYPE_CHECKING, Protocol

from pydantic import BaseModel

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import BackendType, SnakedispatchBackend
from pypsa_app.backend.settings import settings
from snakedispatch.control import validate_job_id as _validate_job_id_format

if TYPE_CHECKING:
    from snakedispatch.control import Stream
    from snakedispatch.models import (
        HealthResponse,
        JobCreate,
        JobStatusResponse,
        TailResponse,
    )

__all__ = [
    "TRANSIENT_STATUSES",
    "CollectResult",
    "ComputeBackend",
    "ComputeError",
    "JobNotFoundError",
    "compute_backend_for",
    "require_valid_job_id",
    "require_valid_workdir",
    "validate_workdir",
]


class CollectResult(BaseModel):
    """What `ComputeBackend.collect` brought back, or found already current.

    `skipped_paths` names every workdir-relative path the pull left alone
    because the hub's own copy was newer (hub-wins), empty for a backend
    that pulled everything or never needed to pull at all.
    """

    skipped_paths: list[str] = []


class ComputeError(DomainError):
    """A refusal or failure talking to a compute backend."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail, status_code=status_code)


class JobNotFoundError(ComputeError):
    """No job with this id exists on this backend. Always constructed with 404."""


# Status codes a caller should treat as worth retrying rather than giving up
# on the run outright (a backend restart, a slow launcher, a mid-request
# connection reset), mirroring the poll loop's own transient/permanent split.
TRANSIENT_STATUSES = frozenset({502, 503, 504})


class ComputeBackend(Protocol):
    """Where a run's job actually executes, local or over HTTP.

    Synchronous: the run flow is a sync Prefect flow polling in a loop, so
    the seam is sync too, each adapter hides its own async surface (an
    in-process event loop, a blocking httpx client) behind it.
    """

    def create(self, job_id: str, spec: JobCreate) -> JobStatusResponse:
        """Launch a new run, or hand back the existing one for the same id."""
        ...

    def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        """This run's current state."""
        ...

    def tail(
        self,
        job_id: str,
        workdir: str,
        stream: Stream,
        offset: int,
        limit: int = 65536,
    ) -> TailResponse:
        """One chunk of `stream` (`console` or `events`), starting at `offset`."""
        ...

    def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        """Terminate the run's process group, a no-op if it already exited."""
        ...

    def delete(self, job_id: str, workdir: str) -> None:
        """Cancel if still live, then remove the job's control directory."""
        ...

    def health(self) -> HealthResponse | None:
        """This backend's launcher-reported health, or `None` if unreachable.

        Never raises: a transport failure or an unparsable response is
        reported as `None`, the same as an adapter that never got an answer.
        """
        ...

    def collect(
        self, job_id: str, workdir: str, pull: list[str] | None
    ) -> CollectResult:
        """Bring the run's outputs back to the hub.

        `pull` is a list of rsync filter patterns, workdir-relative, or
        `None` to pull everything the backend allows. Empty for a backend
        whose runs already execute at the hub, like `LocalComputeBackend`
        and `HttpComputeBackend`.
        """
        ...


def validate_workdir(workdir: str) -> None:
    """Raise `ValueError` unless `workdir` is an absolute path.

    Shared by both adapters so a bad workdir is caught client-side, the same
    way for a local run or an HTTP one, rather than a wasted round trip to
    the HTTP adapter's own launcher (which validates it too, but as a 422
    response `HttpComputeBackend` would otherwise fold into its generic
    "any other >= 400" 502 mapping).
    """
    if not PurePath(workdir).is_absolute():
        msg = f"workdir must be an absolute path: {workdir!r}"
        raise ValueError(msg)


def require_valid_workdir(workdir: str) -> None:
    """`validate_workdir`, mapped to `ComputeError(422, ...)`.

    Shared by every adapter so a bad workdir is caught client-side rather
    than each one mapping the same `ValueError` on its own.
    """
    try:
        validate_workdir(workdir)
    except ValueError as exc:
        raise ComputeError(422, str(exc)) from exc


def require_valid_job_id(job_id: str) -> None:
    """`snakedispatch.control.validate_job_id`, mapped to `ComputeError(422, ...)`.

    Shared by every adapter for the same reason as `require_valid_workdir`.
    """
    try:
        _validate_job_id_format(job_id)
    except ValueError as exc:
        raise ComputeError(422, str(exc)) from exc


def compute_backend_for(row: SnakedispatchBackend) -> ComputeBackend:
    """The `ComputeBackend` for a `SnakedispatchBackend` row, matched on its type.

    `local` builds the in-process adapter, `launcher` the HTTP one against
    `row.url`, `slurm-ssh` the SSH one built from its matching entry in
    `settings.backends_file_path`.
    """
    if row.type == BackendType.LOCAL:
        from pypsa_app.backend.services.runs.compute.local import (  # noqa: PLC0415
            LocalComputeBackend,
        )

        return LocalComputeBackend.from_settings()

    if row.type == BackendType.LAUNCHER:
        if row.url is None:
            msg = f"launcher backend {row.name!r} has no url"
            raise ComputeError(500, msg)

        from pypsa_app.backend.services.runs.compute.http import (  # noqa: PLC0415
            HttpComputeBackend,
        )

        return HttpComputeBackend.from_url(row.url)

    if row.type == BackendType.SLURM_SSH:
        from pypsa_app.backend.services.runs.backends_file import (  # noqa: PLC0415
            SlurmSshBackendSpec,
            load_backends_file,
        )
        from pypsa_app.backend.services.runs.compute.slurm_ssh import (  # noqa: PLC0415
            SlurmSshComputeBackend,
        )

        for spec in load_backends_file(settings.backends_file_path):
            if isinstance(spec, SlurmSshBackendSpec) and spec.name == row.name:
                return SlurmSshComputeBackend.from_spec(spec)
        msg = f"backend {row.name!r} is not declared in the backends file"
        raise ComputeError(500, msg)

    msg = f"backend type {row.type} is not available yet"
    raise ComputeError(501, msg)
