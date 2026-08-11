"""Workflow run routes."""

import logging
import re
import urllib.parse
import uuid
from collections.abc import Sequence
from pathlib import PurePosixPath
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi import Path as PathParam
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    Authorized,
    get_db,
    require_permission,
    require_run,
)
from pypsa_app.backend.api.pagination import FilteredListParams
from pypsa_app.backend.cache import cache
from pypsa_app.backend.models import (
    Permission,
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
)
from pypsa_app.backend.permissions import has_permission
from pypsa_app.backend.schemas.backend import BackendPublicResponse
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.run import (
    OutputFileResponse,
    RunCreate,
    RunListResponse,
    RunResponse,
    RunUpdate,
)
from pypsa_app.backend.services.backend_registry import backend_registry
from pypsa_app.backend.services.callback import send_after_response
from pypsa_app.backend.services.snakedispatch import SnakedispatchError
from pypsa_app.backend.services.sync import (
    SETTLED_STATUSES,
    delete_run_and_remote,
    list_runs_page,
    sync_run_from_job,
)
from pypsa_app.backend.settings import settings

router = APIRouter()
logger = logging.getLogger(__name__)


def _get_user_backends(user: User, db: Session) -> Sequence[SnakedispatchBackend]:
    """Return active backends available to the user.

    Users with RUNS_MANAGE_ALL get all active backends, bypassing the assignment table.
    """
    if has_permission(user, Permission.RUNS_MANAGE_ALL):
        return db.scalars(
            select(SnakedispatchBackend)
            .where(SnakedispatchBackend.is_active.is_(True))
            .order_by(SnakedispatchBackend.name)
        ).all()
    return db.scalars(
        select(SnakedispatchBackend)
        .join(SnakedispatchBackend.users)
        .where(User.id == user.id, SnakedispatchBackend.is_active.is_(True))
        .order_by(SnakedispatchBackend.name)
    ).all()


@router.get("/backends", response_model=list[BackendPublicResponse])
def list_user_backends(
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(Permission.RUNS_VIEW)),
) -> Sequence[SnakedispatchBackend]:
    """Return the backends available to the current user."""
    return _get_user_backends(user, db)


def _build_submit_payload(body: RunCreate) -> dict[str, Any]:
    """Translate a RunCreate body into the Snakedispatch submit_job payload."""
    payload = body.model_dump(
        exclude_none=True,
        exclude={
            "backend_id",
            "import_networks",
            "cache",
            "callback_url",
            "visibility",
        },
    )
    if body.cache:
        payload["cache_key"] = body.cache.key
        payload["cache_dirs"] = body.cache.dirs
    return payload


@router.post("/", response_model=RunResponse, status_code=201)
def create_run(
    body: RunCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(Permission.RUNS_MODIFY)),
) -> RunResponse:
    """Submit a new run."""
    available = _get_user_backends(user, db)
    if not available:
        raise HTTPException(503, "No execution backends available")

    if body.backend_id is not None:
        backend = next((b for b in available if b.id == body.backend_id), None)
        if backend is None:
            raise HTTPException(403, "You don't have access to the requested backend")
    elif len(available) == 1:
        backend = available[0]
    else:
        raise HTTPException(
            400,
            "backend_id is required when multiple backends are available",
        )

    client = backend_registry.require_client(backend.id)

    result = client.submit_job(_build_submit_payload(body))

    run = Run(
        # Snakedispatch sends the id as a JSON string; the column is a real UUID,
        # which SQLite's type processor rejects (postgres coerces it silently).
        job_id=uuid.UUID(result["job_id"]),
        user_id=user.id,
        backend_id=backend.id,
        workflow=result.get("workflow", body.workflow),
        configfile=result.get("configfile", body.configfile),
        snakemake_args=body.snakemake_args,
        extra_files=body.extra_files,
        cache=body.cache.model_dump() if body.cache else None,
        import_networks=body.import_networks,
        callback_url=str(body.callback_url) if body.callback_url else None,
        visibility=body.visibility,
        status=RunStatus(result.get("status", "PENDING")),
    )
    db.add(run)
    db.commit()
    db.refresh(run, ["owner", "backend", "networks"])

    logger.info(
        "Run created",
        extra={
            "run_id": result["job_id"],
            "user": user.username,
            "backend": backend.name,
        },
    )

    return RunResponse.model_validate(run)


@router.get("/", response_model=RunListResponse)
def list_runs(
    filters: FilteredListParams = Depends(),
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(Permission.RUNS_VIEW)),
) -> RunListResponse:
    """List runs visible to the current user."""
    return list_runs_page(db, user, filters)


@router.get("/{run_id}", response_model=RunResponse)
def get_run(
    background_tasks: BackgroundTasks,
    auth: Authorized[Run] = Depends(require_run("read")),
    db: Session = Depends(get_db),
) -> RunResponse:
    """Get run detail."""
    run = auth.model
    # Sync from Snakedispatch if not in terminal state
    if run.status not in SETTLED_STATUSES:
        client = backend_registry.get_client(run.backend_id)
        if client:
            try:
                job = client.get_job(str(run.job_id))
                needs_callback = sync_run_from_job(run, job, db)
                db.commit()
                if needs_callback:
                    send_after_response(background_tasks, run)
            except SnakedispatchError:
                logger.warning("Run sync failed for %s", run.job_id, exc_info=True)

    return RunResponse.model_validate(run)


@router.patch("/{run_id}", response_model=RunResponse)
def update_run(
    body: RunUpdate,
    auth: Authorized[Run] = Depends(require_run("modify")),
    db: Session = Depends(get_db),
) -> RunResponse:
    """Update run properties. Only owner or admin can update."""
    run = auth.model
    if body.visibility is not None:
        run.visibility = body.visibility
    db.commit()
    db.refresh(run)
    return RunResponse.model_validate(run)


def _demo_run_logs(run: Run, format: Literal["text"] | None) -> StreamingResponse:
    """Serve fixture logs in demo mode, matching the live text/SSE responses."""
    if run.status in {RunStatus.PENDING, RunStatus.SETUP}:
        body = "Waiting for logs...\n"
    else:
        log_path = settings.data_dir_path / "pypsa_demo_run_logs.txt"
        body = log_path.read_text() if log_path.exists() else "(no demo logs file)\n"
    if format == "text":
        return StreamingResponse(iter([body]), media_type="text/plain")
    sse_payload = (
        "".join(f"data: {line}\n\n" for line in body.splitlines())
        + "event: done\ndata: \n\n"
    )
    return StreamingResponse(
        iter([sse_payload]),
        media_type="text/event-stream",
    )


@router.get("/{run_id}/logs")
def stream_run_logs(
    auth: Authorized[Run] = Depends(require_run("read")),
    format: Literal["text"] | None = Query(
        None, description="'text' for plain text logs"
    ),
) -> StreamingResponse:
    """Stream live logs via SSE, or plain text with ?format=text."""
    run = auth.model
    if settings.demo_mode:
        return _demo_run_logs(run, format)
    sd_client = backend_registry.require_client(run.backend_id)
    if format == "text":
        return StreamingResponse(
            sd_client.get_job_logs_text(str(run.job_id)),
            media_type="text/plain",
        )
    return StreamingResponse(
        sd_client.subscribe_job_logs(str(run.job_id)),
        media_type="text/event-stream",
    )


def _get_job_outputs(job_id: str, backend_id: str) -> list[dict[str, Any]]:
    """Fetch job outputs via Snakedispatch."""
    client = backend_registry.get_client(uuid.UUID(backend_id))
    if client is None:
        return []
    return client.get_job_outputs(job_id)


def _demo_run_workflow(run: Run) -> dict[str, Any]:
    """Serve a workflow fixture in demo mode, or an empty workflow if absent."""
    import json  # noqa: PLC0415  local: only the demo branch parses json

    fixture = settings.data_dir_path / "demo_workflows" / f"{run.job_id}.json"
    if fixture.exists():
        return json.loads(fixture.read_text())
    return {"rules": [], "rulegraph": {"nodes": []}, "errors": []}


@router.get("/{run_id}/workflow", response_model=dict[str, Any])
def get_run_workflow(
    auth: Authorized[Run] = Depends(require_run("read")),
) -> dict[str, Any]:
    """Get workflow metadata (DAG, rules, jobs, errors) for a run."""
    run = auth.model
    if settings.demo_mode:
        return _demo_run_workflow(run)
    client = backend_registry.require_client(run.backend_id)
    return client.get_job_workflow(str(run.job_id))


@router.get("/{run_id}/outputs", response_model=list[OutputFileResponse])
def list_run_outputs(
    auth: Authorized[Run] = Depends(require_run("read")),
) -> list[dict[str, Any]]:
    """List output files for a completed run."""
    run = auth.model
    # TTL read here, not at import, so a settings change takes effect without a restart.
    cached = cache("run_outputs", ttl=settings.run_outputs_cache_ttl)(_get_job_outputs)
    return cached(str(run.job_id), str(run.backend_id))


@router.get("/{run_id}/outputs/{path:path}")
def download_run_output(
    path: str = PathParam(..., description="File path relative to work directory"),
    format: Literal["text"] | None = Query(
        None, description="'text' for inline plain text"
    ),
    auth: Authorized[Run] = Depends(require_run("read")),
) -> StreamingResponse:
    """Download an output file, or display inline with ?format=text."""
    run = auth.model
    if ".." in PurePosixPath(path).parts:
        raise HTTPException(400, "Invalid path")
    sd_client = backend_registry.require_client(run.backend_id)
    if format == "text":
        return StreamingResponse(
            sd_client.download_job_output(str(run.job_id), path),
            media_type="text/plain",
            headers={"Content-Disposition": "inline"},
        )
    filename = urllib.parse.quote(
        re.sub(r'[\x00-\x1f\x7f"\\;]', "_", path.rsplit("/", 1)[-1])
    )
    return StreamingResponse(
        sd_client.download_job_output(str(run.job_id), path),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


@router.post("/{run_id}/cancel", response_model=MessageResponse)
def cancel_run(
    background_tasks: BackgroundTasks,
    auth: Authorized[Run] = Depends(require_run("modify")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Cancel a running run. Keeps the record visible."""
    run = auth.model

    sd_client = backend_registry.require_client(run.backend_id)
    try:
        result = sd_client.cancel_job(str(run.job_id))
        needs_callback = sync_run_from_job(run, result, db)
        db.commit()
        if needs_callback:
            send_after_response(background_tasks, run)
    except SnakedispatchError as e:
        if e.status_code in (404, 409):
            if run.status not in SETTLED_STATUSES:
                run.status = RunStatus.CANCELLED
                db.commit()
                send_after_response(background_tasks, run)
        else:
            raise

    logger.info(
        "Run cancelled",
        extra={
            "run_id": str(run.job_id),
            "user": auth.user.username,
        },
    )

    return MessageResponse(message="Run cancelled")


@router.delete("/{run_id}", response_model=MessageResponse)
def delete_run(
    auth: Authorized[Run] = Depends(require_run("modify")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Delete a run, cancel if still active, and delete the DB row."""
    run = auth.model
    run_id = str(run.job_id)
    message = delete_run_and_remote(run, db)

    logger.info(
        "Run removed",
        extra={
            "run_id": run_id,
            "user": auth.user.username,
        },
    )

    return MessageResponse(message=message)
