"""Workflow run routes."""

import asyncio
import logging
from collections.abc import Iterator, Sequence
from typing import Annotated, Any, Literal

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
    RunStatus,
    SnakedispatchBackend,
    User,
    utcnow,
)
from pypsa_app.backend.pagination import FilteredListParams
from pypsa_app.backend.permissions import can_modify
from pypsa_app.backend.schemas.backend import BackendPublicResponse
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.run import (
    ConfigDeviationsResponse,
    RunCreate,
    RunListResponse,
    RunResponse,
    RunUpdate,
)
from pypsa_app.backend.services.backend_registry import (
    BackendRegistry,
    is_local_backend,
)
from pypsa_app.backend.services.callback import send_after_response
from pypsa_app.backend.services.config_deviations import compute_deviations
from pypsa_app.backend.services.project_workdir import (
    has_workflow_clone,
    project_dir,
    resolve_workdir_file,
)
from pypsa_app.backend.services.run_dispatch import (
    RunCreateParams,
    dispatch_run,
    get_user_backends,
    resolve_run_target,
)
from pypsa_app.backend.services.run_live import (
    NoWorkflowDataError,
    await_hpc_job_id,
    cancel_prefect_run,
    local_run_workflow,
    prefect_log_sse,
    prefect_log_text_stream,
    refresh_local_run,
)
from pypsa_app.backend.services.run_queries import delete_run_and_remote, list_runs_page
from pypsa_app.backend.services.run_status import TERMINAL_STATUSES, apply_progress
from pypsa_app.backend.services.snakedispatch import SnakedispatchError
from pypsa_app.backend.services.workdir_git import show_file
from pypsa_app.backend.services.workspace import ensure_ground_truth
from pypsa_app.backend.settings import settings
from snakedispatch.events import latest_progress, parse_events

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
    ``dispatch_run`` picks the flow that executes it (in-process for local,
    through Snakedispatch for anything else).
    """
    if body.env_vars:
        raise HTTPException(422, "env_vars are not supported yet")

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
    db: Annotated[Session, Depends(get_db)],
    registry: Annotated[BackendRegistry, Depends(get_backend_registry)],
) -> RunResponse:
    """Get run detail."""
    run = auth.model
    if run.status not in TERMINAL_STATUSES:
        if run.snakedispatch_job_id is None:
            # Local runs are never polled: the flow itself pushes status at
            # start and completion. A live read only refreshes job counts.
            refresh_local_run(run, db)
        elif run.project is not None:
            client = registry.get_client(run.backend_id)
            if client:
                try:
                    # Status is the wrapper flow's job to write and the
                    # reconcile poller's to catch if it doesn't — a live read
                    # here only refreshes the counters the UI polls while it
                    # waits off the run's events tail, never the status itself.
                    chunk = client.tail(
                        str(run.snakedispatch_job_id),
                        str(project_dir(run.project)),
                        "events",
                        0,
                    )
                    progress = latest_progress(parse_events(chunk["data"]))
                    if progress is not None:
                        apply_progress(run, *progress)
                        db.commit()
                except SnakedispatchError:
                    logger.warning("Run sync failed for %s", run.id, exc_info=True)

    return RunResponse.model_validate(run)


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
    registry: Annotated[BackendRegistry, Depends(get_backend_registry)],
    output_format: Annotated[
        Literal["text"] | None,
        Query(alias="format", description="'text' for plain text logs"),
    ] = None,
) -> StreamingResponse:
    """Stream live logs via SSE, or plain text with ?format=text.

    A local run has no Snakedispatch client to ask; its logs live in Prefect,
    keyed by the run's own id (the flow run it executes as). An HPC run with
    no job id yet is mid-dispatch, not local: this waits it out rather than
    falling into the Prefect branch and staying there for the run's whole
    life, since a caller (the frontend's log view) opens this stream once on
    mount and never re-branches later.
    """
    run = auth.model
    job_id = run.snakedispatch_job_id
    if not is_local_backend(run.backend) and job_id is None:
        job_id = await await_hpc_job_id(run.id)

    if job_id is None:
        if output_format == "text":
            return StreamingResponse(
                prefect_log_text_stream(run.id), media_type="text/plain"
            )
        return StreamingResponse(
            prefect_log_sse(run.id), media_type="text/event-stream"
        )

    if run.project is None:
        raise HTTPException(404, "Run has no workdir to read logs from")
    sd_client = registry.require_client(run.backend_id)
    workdir = str(project_dir(run.project))
    if output_format == "text":

        def _text_lines() -> Iterator[bytes]:
            for line in sd_client.iter_console_lines(str(job_id), workdir):
                yield f"{line}\n".encode()

        return StreamingResponse(_text_lines(), media_type="text/plain")

    def _sse_lines() -> Iterator[bytes]:
        for line in sd_client.iter_console_lines(str(job_id), workdir):
            yield f"data: {line}\n\n".encode()
        yield b"event: done\ndata: \n\n"

    return StreamingResponse(_sse_lines(), media_type="text/event-stream")


@router.get("/{run_id}/workflow")
def get_run_workflow(
    auth: Annotated[Authorized[Run], Depends(require_run("read"))],
) -> dict[str, Any]:
    """Get workflow metadata (DAG, rules, jobs, errors) for a run.

    Branches on the run's backend, not job-id presence: an HPC run with no
    job id yet is mid-dispatch, not local, and must not read whatever the
    project's local snkmt database happens to hold from an unrelated local
    run. A single GET, polled by the frontend, so a pre-submit HPC run simply
    404s until the wrapper flow's submit call lands rather than waiting here.

    The stateless launcher carries no DAG/rules data of its own (it only
    tracks one job's console and events streams), so an HPC run has no
    substitute for this yet — 404 same as a run with no data at all.
    """
    run = auth.model
    if is_local_backend(run.backend):
        if run.project is None:
            msg = "Workflow data not available for this run"
            raise NoWorkflowDataError(msg)
        return local_run_workflow(run.project)

    msg = "Workflow data not available for this run"
    raise NoWorkflowDataError(msg)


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
    teardown does the process killing (local) or the remote cancel (HPC's
    ``finally``). The Snakedispatch cancel below is a courtesy on top of that
    for an HPC run, best-effort: the flow's own poll loop would eventually
    give up on a 404'd job regardless.
    """
    run = auth.model

    if run.snakedispatch_job_id is not None and run.project is not None:
        sd_client = registry.require_client(run.backend_id)
        try:
            sd_client.cancel_job(
                str(run.snakedispatch_job_id), str(project_dir(run.project))
            )
        except SnakedispatchError:
            logger.warning(
                "Snakedispatch cancel failed for run %s", run.id, exc_info=True
            )

    # Best-effort: Prefect orchestrates the actual transition. The row
    # settles here regardless, so a UI waiting on this response sees
    # CANCELLED even if the flow takes a moment to catch up, or if Prefect
    # itself is unreachable right now — an outage here must not 500 the
    # route after the Snakedispatch cancel above already went through, nor
    # skip marking the row and firing its callback.
    try:
        asyncio.run(cancel_prefect_run(run.id))
    except Exception:
        logger.warning("Prefect cancel failed for run %s", run.id, exc_info=True)
    if run.status not in TERMINAL_STATUSES:
        run.status = RunStatus.CANCELLED
        if run.completed_at is None:
            run.completed_at = utcnow()
        db.commit()
        send_after_response(background_tasks, run)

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
    message = delete_run_and_remote(run, db, registry)

    logger.info(
        "Run removed",
        extra={
            "run_id": run_id,
            "user": auth.user.username,
        },
    )

    return MessageResponse(message=message)
