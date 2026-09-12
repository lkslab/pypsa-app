"""Workflow run routes."""

import logging
from collections.abc import Sequence
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi import Path as PathParam
from fastapi.responses import PlainTextResponse, StreamingResponse
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    UNSET,
    Authorized,
    get_backend_registry,
    get_db,
    load_project,
    require_permission,
    require_run,
    resolve_project_assignment,
)
from pypsa_app.backend.api.utils.streaming import file_download_response
from pypsa_app.backend.models import (
    Permission,
    Run,
    SnakedispatchBackend,
    User,
)
from pypsa_app.backend.pagination import FilteredListParams
from pypsa_app.backend.permissions import can_modify
from pypsa_app.backend.schemas.backend import BackendPublicResponse
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.run import (
    ConfigDeviationsResponse,
    RunCreate,
    RunJobsResponse,
    RunListResponse,
    RunResponse,
    RunUpdate,
)
from pypsa_app.backend.services import run_control
from pypsa_app.backend.services.backend_registry import BackendRegistry
from pypsa_app.backend.services.callback import send_pending
from pypsa_app.backend.services.config_deviations import compute_deviations
from pypsa_app.backend.services.project_workdir import (
    has_workflow_clone,
    resolve_workdir_file,
)
from pypsa_app.backend.services.run_dispatch import (
    RunCreateParams,
    dispatch_run,
    get_user_backends,
    resolve_run_target,
)
from pypsa_app.backend.services.run_logs import console_sse, console_text
from pypsa_app.backend.services.run_queries import list_runs_page
from pypsa_app.backend.services.run_record import jobs_response
from pypsa_app.backend.services.workdir_git import show_file
from pypsa_app.backend.services.workspace import ensure_ground_truth
from pypsa_app.backend.settings import settings

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/backends", response_model=list[BackendPublicResponse])
def list_user_backends(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission(Permission.RUNS_VIEW))],
) -> Sequence[SnakedispatchBackend]:
    """Return the backends available to the current user."""
    return get_user_backends(user, db)


@router.post("/", status_code=201)
async def create_run(
    body: RunCreate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission(Permission.RUNS_MODIFY))],
) -> RunResponse:
    """Submit a new run inside its project's workdir.

    A provisioned project runs its pinned workflow, a registered one the
    user's own checkout in place. One creation path for every backend:
    every run is the same Prefect flow (``tasks/run_flow.py``) over the
    ``ComputeBackend`` resolved for it, in-process for local, over
    Snakedispatch's HTTP routes for anything else.
    """
    project = load_project(db, body.project_id)
    if project is None or not can_modify(user, project):
        raise HTTPException(404, "Project not found")

    backend, workflow = resolve_run_target(
        db,
        user=user,
        project=project,
        backend_id=body.backend_id,
        extra_files=body.extra_files,
    )

    params = RunCreateParams(
        workflow=workflow,
        configfile=body.configfile,
        snakemake_args=body.snakemake_args,
        extra_files=body.extra_files,
        callback_url=str(body.callback_url) if body.callback_url else None,
        visibility=body.visibility,
    )
    run = await dispatch_run(
        db, user=user, project=project, backend=backend, params=params
    )

    logger.info(
        "Run created",
        extra={
            "run_id": str(run.id),
            "user": user.username,
            "backend": backend.name,
        },
    )
    return RunResponse.model_validate(run)


@router.get("/")
def list_runs(
    filters: Annotated[FilteredListParams, Query()],
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission(Permission.RUNS_VIEW))],
) -> RunListResponse:
    """List runs visible to the current user."""
    return list_runs_page(db, user, filters)


@router.get("/{run_id}")
def get_run(
    auth: Annotated[Authorized[Run], Depends(require_run("read"))],
) -> RunResponse:
    """Get run detail, read straight off the row.

    Progress, job counts and status all come off the run's own flow
    (``tasks/run_flow.py``, with the reconcile poller as crash net), so this
    never refreshes anything live.
    """
    return RunResponse.model_validate(auth.model)


@router.get("/{run_id}/jobs")
def get_run_jobs(
    auth: Annotated[Authorized[Run], Depends(require_run("read"))],
    db: Annotated[Session, Depends(get_db)],
) -> RunJobsResponse:
    """Every ``run_jobs`` row for this run, plus per-rule aggregates and the DAG.

    One query over the projected rows (``services/run_record.py``), identical
    for a live and a finished run.
    """
    return jobs_response(db, auth.model)


@router.get("/{run_id}/config", response_class=PlainTextResponse)
def get_run_config(
    auth: Annotated[Authorized[Run], Depends(require_run("read"))],
) -> PlainTextResponse:
    """Return the config file snapshot captured when the run was created."""
    run = auth.model
    if run.config_snapshot is None:
        raise HTTPException(404, "No config snapshot for this run")
    return PlainTextResponse(run.config_snapshot)


@router.get("/{run_id}/config/deviations")
def get_run_config_deviations(
    auth: Annotated[Authorized[Run], Depends(require_run("read"))],
    db: Annotated[Session, Depends(get_db)],
) -> ConfigDeviationsResponse:
    """How the run's frozen config deviates from the workflow's stock default.

    The user side is the run's frozen snapshot, the default side is read from
    the project's pinned commit, so the baseline never moves under later edits.
    """
    run = auth.model
    if run.config_snapshot is None:
        raise HTTPException(404, "No config snapshot for this run")
    if run.project is None:
        raise HTTPException(404, "Run is not attached to a project")
    pin = ensure_ground_truth(db, run.project)
    if pin is None or not has_workflow_clone(run.project):
        raise HTTPException(404, "Project has no pinned workspace")
    default_yaml = show_file(run.project, pin, settings.workflow_default_config)
    if default_yaml is None:
        raise HTTPException(404, "Default config is absent at the pinned commit")
    deviations = compute_deviations(default_yaml, run.config_snapshot)
    return ConfigDeviationsResponse(
        base_sha=pin,
        configfile=run.configfile or "",
        default_config_path=settings.workflow_default_config,
        deviations=deviations,
    )


@router.patch("/{run_id}")
def update_run(
    body: RunUpdate,
    auth: Annotated[Authorized[Run], Depends(require_run("modify"))],
    db: Annotated[Session, Depends(get_db)],
) -> RunResponse:
    """Update run properties. Only owner or admin can update."""
    run = auth.model
    if body.visibility is not None:
        run.visibility = body.visibility
    project = resolve_project_assignment(db, auth.user, run.user_id, body)
    if project is not UNSET:
        run.project_id = project
    db.commit()
    db.refresh(run)
    return RunResponse.model_validate(run)


@router.get("/{run_id}/logs")
async def stream_run_logs(
    auth: Annotated[Authorized[Run], Depends(require_run("read"))],
    output_format: Annotated[
        Literal["text"] | None,
        Query(alias="format", description="'text' for plain text logs"),
    ] = None,
) -> StreamingResponse:
    """Stream the run's app-side console log via SSE, or plain text with
    ?format=text.

    Reads only ``services/run_logs.py``'s tail over the log file the flow
    itself appended to (``services/run_storage.py``) plus the row's own
    status; no backend and no Prefect involved. A run that has not launched
    yet streams an empty file until its row turns terminal or lines land.
    """
    run_id = auth.model.id
    if output_format == "text":
        return StreamingResponse(console_text(run_id), media_type="text/plain")
    return StreamingResponse(console_sse(run_id), media_type="text/event-stream")


@router.get("/{run_id}/outputs/{path:path}")
def download_run_output(
    path: Annotated[str, PathParam(description="File path relative to work directory")],
    auth: Annotated[Authorized[Run], Depends(require_run("read"))],
    output_format: Annotated[
        Literal["text"] | None,
        Query(alias="format", description="'text' for inline plain text"),
    ] = None,
) -> StreamingResponse:
    """Download an output file, or display inline with ?format=text."""
    run = auth.model
    if run.project is None:
        raise HTTPException(404, "File not found")
    file_path = resolve_workdir_file(run.project, path)
    return file_download_response(file_path, path, output_format)


@router.post("/{run_id}/cancel")
def cancel_run(
    background_tasks: BackgroundTasks,
    auth: Annotated[Authorized[Run], Depends(require_run("modify"))],
    db: Annotated[Session, Depends(get_db)],
    registry: Annotated[BackendRegistry, Depends(get_backend_registry)],
) -> MessageResponse:
    """Cancel a running run. Keeps the record visible.

    Every run, local or HPC, executes as a Prefect flow now, so stopping that
    flow is what actually tears down execution either way — the flow's own
    ``finally`` does the process killing (local) or the remote cancel (HPC).
    ``run_control.cancel_run`` settles the row and hands back its callback,
    sent here once the response itself has gone out.
    """
    run = auth.model
    pending = run_control.cancel_run(db, run, registry)
    if pending is not None:
        background_tasks.add_task(send_pending, pending)

    logger.info(
        "Run cancelled",
        extra={
            "run_id": str(run.id),
            "user": auth.user.username,
        },
    )

    return MessageResponse(message="Run cancelled")


@router.delete("/{run_id}")
def delete_run(
    auth: Annotated[Authorized[Run], Depends(require_run("modify"))],
    db: Annotated[Session, Depends(get_db)],
    registry: Annotated[BackendRegistry, Depends(get_backend_registry)],
) -> MessageResponse:
    """Delete a run, cancel if still active, and delete the DB row."""
    run = auth.model
    run_id = str(run.id)
    run_control.delete_run(db, run, registry)

    logger.info(
        "Run removed",
        extra={
            "run_id": run_id,
            "user": auth.user.username,
        },
    )

    return MessageResponse(message="Run removed")
