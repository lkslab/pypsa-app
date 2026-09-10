"""The launcher's six routes and its one error-translation seam.

Every route takes `workdir` explicitly (the launcher is stateless: it keeps
no association between a job id and a workdir outside the control directory
itself) and validates it absolute before touching a `ShellBackend`. Error
mapping lives here and nowhere else: `ValueError` (a bad job id or a
non-absolute workdir) -> 422, `JobNotFoundError` -> 404, `LaunchError` -> 500
with its message, `TransportError` -> 503.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import PurePath
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, HTTPException, Response

from snakedispatch.backend import JobNotFoundError, LaunchError, ShellBackend
from snakedispatch.control import (
    Stream,  # noqa: TC001 fastapi resolves this path-param annotation at runtime, not just for type-checking
)
from snakedispatch.deps import get_backend
from snakedispatch.models import (
    HealthResponse,
    JobCreate,
    JobStatusResponse,
    TailResponse,
)
from snakedispatch.transport import TransportError

if TYPE_CHECKING:
    from collections.abc import Iterator

router = APIRouter()

BackendDep = Annotated[ShellBackend, Depends(get_backend)]


@contextmanager
def _map_errors() -> Iterator[None]:
    """Translate the launcher's exceptions to HTTP status codes."""
    try:
        yield
    except JobNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except LaunchError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    except TransportError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _validated_workdir(workdir: str) -> str:
    """`workdir` unchanged if absolute; raises `ValueError` otherwise."""
    if not PurePath(workdir).is_absolute():
        msg = f"workdir must be an absolute path: {workdir!r}"
        raise ValueError(msg)
    return workdir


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
    with _map_errors():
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
    with _map_errors():
        workdir = _validated_workdir(workdir)
        return await backend.status(job_id, workdir)


@router.get("/jobs/{job_id}/tail/{stream}")
async def tail_job(
    job_id: str,
    stream: Stream,
    workdir: str,
    backend: BackendDep,
    offset: int = 0,
    limit: int = 1 << 16,
) -> TailResponse:
    """One chunk of `stream` (`console` or `events`), starting at `offset`."""
    with _map_errors():
        workdir = _validated_workdir(workdir)
        return await backend.tail(job_id, workdir, stream, offset, limit)


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(
    job_id: str,
    workdir: str,
    backend: BackendDep,
) -> JobStatusResponse:
    """Terminate the run's process group; a no-op if it already exited."""
    with _map_errors():
        workdir = _validated_workdir(workdir)
        return await backend.cancel(job_id, workdir)


@router.delete("/jobs/{job_id}", status_code=204)
async def delete_job(
    job_id: str,
    workdir: str,
    backend: BackendDep,
) -> Response:
    """Cancel if still live, then remove the control directory."""
    with _map_errors():
        workdir = _validated_workdir(workdir)
        await backend.delete(job_id, workdir)
    return Response(status_code=204)


@router.get("/health")
async def health(backend: BackendDep, response: Response) -> HealthResponse:
    """Whether this launcher's transport is reachable, on every call."""
    ok = await backend.health()
    if not ok:
        response.status_code = 503
    return HealthResponse(status="ok" if ok else "degraded", transport=ok)
