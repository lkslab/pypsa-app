"""The launcher's six routes and its one error-translation seam.

Every route takes `workdir` explicitly (the launcher is stateless, it keeps
no association between a job id and a workdir outside the control directory
itself). `job_id` and `workdir` are validated *before* the backend is ever
touched, so a `ValueError` there always means a bad request, mapped to 422.
Once inside the backend, `JobNotFoundError` -> 404, `LaunchError` -> 500 with
its message, `TransportError` -> 503, `LocalRunsDisabledError` -> 503 with a
client-facing detail, `LauncherBusyError` -> 503 with a client-facing detail
(the app's `TRANSIENT_STATUSES` retries it), `WorkdirBusyError` -> 409 with a
client-facing detail. A `ValueError` raised from parsing a
corrupt control file (a partially written `exitcode` or `pid`, a truncated
`git.json`) is a launcher-side bug, not a bad request, and is left to fall
through to FastAPI's default 500 rather than misreported as 422. Error
mapping lives here and nowhere else.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import PurePath
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from snakedispatch.backend import (
    JobNotFoundError,
    LauncherBusyError,
    LaunchError,
    LocalRunsDisabledError,
    ShellBackend,
    WorkdirBusyError,
)
from snakedispatch.control import Stream, validate_job_id
from snakedispatch.deps import get_backend
from snakedispatch.models import (
    HealthResponse,  # noqa: TC001 FastAPI resolves route annotations at runtime
    JobCreate,  # noqa: TC001 FastAPI resolves route annotations at runtime
    JobStatusResponse,  # noqa: TC001 FastAPI resolves route annotations at runtime
    TailResponse,  # noqa: TC001 FastAPI resolves route annotations at runtime
)
from snakedispatch.transport import TransportError

if TYPE_CHECKING:
    from collections.abc import Iterator

router = APIRouter()

BackendDep = Annotated[ShellBackend, Depends(get_backend)]
# `ge=0` rejects a negative offset/limit as a uniform 422 before either ever
# reaches a transport, where the same value fails in a transport-dependent way
# (a `ValueError` from `Path.seek` locally, a `TransportError` from a remote
# one).
OffsetQuery = Annotated[int, Query(ge=0)]
LimitQuery = Annotated[int, Query(ge=0)]


@contextmanager
def _map_validation_errors() -> Iterator[None]:
    """A bad job id or a non-absolute workdir is the only thing that is 422."""
    try:
        yield
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@contextmanager
def _map_backend_errors() -> Iterator[None]:
    """Translate the backend's own exceptions to HTTP status codes."""
    try:
        yield
    except JobNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LaunchError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    except TransportError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except LocalRunsDisabledError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except LauncherBusyError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except WorkdirBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _validate_request(job_id: str, workdir: str) -> None:
    """Validate `job_id` and `workdir` together, raises `ValueError`."""
    validate_job_id(job_id)
    if not PurePath(workdir).is_absolute():
        msg = f"workdir must be an absolute path: {workdir!r}"
        raise ValueError(msg)


@router.put("/jobs/{job_id}", status_code=201)
async def create_job(
    job_id: str,
    spec: JobCreate,
    response: Response,
    backend: BackendDep,
) -> JobStatusResponse:
    """Launch a run, or hand back the existing one for the same id.

    201 on a fresh launch, 200 when a control directory for `job_id` already
    existed (idempotent retry).
    """
    with _map_validation_errors():
        validate_job_id(job_id)
    with _map_backend_errors():
        status, created = await backend.create(job_id, spec)
    if not created:
        response.status_code = 200
    return status


@router.get("/jobs/{job_id}")
async def get_job(
    job_id: str,
    workdir: str,
    backend: BackendDep,
) -> JobStatusResponse:
    """This run's current state, derived from its control directory."""
    with _map_validation_errors():
        _validate_request(job_id, workdir)
    with _map_backend_errors():
        return await backend.status(job_id, workdir)


@router.get("/jobs/{job_id}/tail/{stream}")
async def tail_job(
    job_id: str,
    stream: Stream,
    workdir: str,
    backend: BackendDep,
    offset: OffsetQuery = 0,
    limit: LimitQuery = 1 << 16,
) -> TailResponse:
    """One chunk of `stream` (`console` or `events`), starting at `offset`."""
    with _map_validation_errors():
        _validate_request(job_id, workdir)
    with _map_backend_errors():
        return await backend.tail(job_id, workdir, stream, offset, limit)


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(
    job_id: str,
    workdir: str,
    backend: BackendDep,
) -> JobStatusResponse:
    """Terminate the run's process group, a no-op if it already exited."""
    with _map_validation_errors():
        _validate_request(job_id, workdir)
    with _map_backend_errors():
        return await backend.cancel(job_id, workdir)


@router.delete("/jobs/{job_id}", status_code=204)
async def delete_job(
    job_id: str,
    workdir: str,
    backend: BackendDep,
) -> Response:
    """Cancel if still live, then remove the control directory."""
    with _map_validation_errors():
        _validate_request(job_id, workdir)
    with _map_backend_errors():
        await backend.delete(job_id, workdir)
    return Response(status_code=204)


@router.get("/health")
async def health(backend: BackendDep, response: Response) -> HealthResponse:
    """This launcher's transport reachability and configured runtime, on every call."""
    result = await backend.health()
    if result.status == "degraded":
        response.status_code = 503
    return result
