"""Workflow run routes."""

import asyncio
import logging
import urllib.parse
import uuid
from collections.abc import Sequence
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi import Path as PathParam
from fastapi.responses import PlainTextResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    UNSET,
    Authorized,
    get_db,
    load_project,
    require_permission,
    require_run,
    resolve_project_assignment,
)
from pypsa_app.backend.api.pagination import FilteredListParams
from pypsa_app.backend.api.routes.projects import file_download_response
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Permission,
    Project,
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
    _utcnow,
)
from pypsa_app.backend.permissions import can_modify, has_permission
from pypsa_app.backend.schemas.backend import BackendPublicResponse
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.run import (
    ConfigDeviationsResponse,
    OutputFileResponse,
    RunCreate,
    RunListResponse,
    RunResponse,
    RunUpdate,
)
from pypsa_app.backend.services.backend_registry import (
    LOCAL_BACKEND_URL,
    backend_registry,
)
from pypsa_app.backend.services.callback import send_after_response
from pypsa_app.backend.services.config_deviations import compute_deviations
from pypsa_app.backend.services.project_workdir import (
    ensure_project_dirs,
    list_workdir,
    resolve_workdir_file,
)
from pypsa_app.backend.services.run_dispatch import RunCreateParams, dispatch_run
from pypsa_app.backend.services.run_live import (
    NoWorkflowDataError,
    cancel_prefect_run,
    local_run_workflow,
    prefect_log_sse,
    prefect_log_text_stream,
    refresh_local_run,
)
from pypsa_app.backend.services.run_queries import delete_run_and_remote, list_runs_page
from pypsa_app.backend.services.run_status import TERMINAL_STATUSES, apply_job_progress
from pypsa_app.backend.services.snakedispatch import SnakedispatchError
from pypsa_app.backend.services.workdir_git import has_workflow_clone, show_file
from pypsa_app.backend.services.workspace import ensure_ground_truth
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
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission(Permission.RUNS_VIEW))],
) -> Sequence[SnakedispatchBackend]:
    """Return the backends available to the current user."""
    return _get_user_backends(user, db)


def _pin_workflow(project: Project, body_workflow: str | None) -> str:
    """Resolve the workflow the run executes, pinning the project on first use.

    Unpinned needs a workflow to pin, a pinned project rejects a different one.
    """
    if project.workflow_url is None:
        if not body_workflow:
            raise HTTPException(
                422, "project has no workflow yet; pass one on the first run"
            )
        parsed = urllib.parse.urlparse(body_workflow)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise HTTPException(422, "workflow must be an http(s) git URL")
        project.workflow_url = body_workflow
        return body_workflow
    if body_workflow and body_workflow != project.workflow_url:
        raise HTTPException(409, "project is already pinned to a different workflow")
    return project.workflow_url


def _guard_ref(project: Project, git_ref: str | None) -> None:
    """Reject per-run ref switching. A run executes the tree as pinned.

    None, or a ref matching the pinned ref or sha, passes. Anything else is a
    409 naming the pin the project is locked to.
    """
    if git_ref is None or git_ref in (project.workflow_ref, project.workflow_sha):
        return
    pinned = project.workflow_ref or project.workflow_sha
    if pinned is None:
        raise HTTPException(
            409,
            detail=(
                "per-run ref switching was removed; "
                "this project has no ground truth pinned yet"
            ),
        )
    raise HTTPException(
        409,
        detail=(
            f"per-run ref switching was removed; this project is pinned to {pinned}"
        ),
    )


@router.post("/", status_code=201)
async def create_run(
    body: RunCreate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission(Permission.RUNS_MODIFY))],
) -> RunResponse:
    """Submit a new run inside its project's keyed workdir.

    One creation path for every backend: ``dispatch_run`` picks the flow that
    executes it (in-process for local, through Snakedispatch for anything
    else).
    """
    if body.env_vars:
        raise HTTPException(422, "env_vars are not supported yet")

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

    project = load_project(db, body.project_id)
    if project is None or not can_modify(user, project):
        raise HTTPException(404, "Project not found")

    _guard_ref(project, body.git_ref)
    workflow = _pin_workflow(project, body.workflow)
    ensure_project_dirs(project.id)

    params = RunCreateParams(
        workflow=workflow,
        configfile=body.configfile,
        git_ref=body.git_ref,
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
    filters: Annotated[FilteredListParams, Depends()],
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission(Permission.RUNS_VIEW))],
) -> RunListResponse:
    """List runs visible to the current user."""
    return list_runs_page(db, user, filters)


@router.get("/{run_id}")
def get_run(
    auth: Annotated[Authorized[Run], Depends(require_run("read"))],
    db: Annotated[Session, Depends(get_db)],
) -> RunResponse:
    """Get run detail."""
    run = auth.model
    if run.status not in TERMINAL_STATUSES:
        if run.snakedispatch_job_id is None:
            # Local runs are never polled: the flow itself pushes status at
            # start and completion. A live read only refreshes job counts.
            refresh_local_run(run, db)
        else:
            client = backend_registry.get_client(run.backend_id)
            if client:
                try:
                    job = client.get_job(str(run.snakedispatch_job_id))
                    # Status is the wrapper flow's job to write and the
                    # reconcile poller's to catch if it doesn't — a live read
                    # here only refreshes the counters the UI polls while it
                    # waits, never the status itself.
                    apply_job_progress(run, job)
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
    if pin is None or not has_workflow_clone(run.project.id):
        raise HTTPException(404, "Project has no pinned workspace")
    default_yaml = show_file(run.project.id, pin, settings.workflow_default_config)
    if default_yaml is None:
        raise HTTPException(404, "Default config is absent at the pinned commit")
    try:
        deviations = compute_deviations(default_yaml, run.config_snapshot)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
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


def _demo_run_logs(
    run: Run, output_format: Literal["text"] | None
) -> StreamingResponse:
    """Serve fixture logs in demo mode, matching the live text/SSE responses."""
    if run.status == RunStatus.QUEUED:
        body = "Waiting for logs...\n"
    else:
        log_path = settings.data_dir_path / "pypsa_demo_run_logs.txt"
        body = log_path.read_text() if log_path.exists() else "(no demo logs file)\n"
    if output_format == "text":
        return StreamingResponse(iter([body]), media_type="text/plain")
    sse_payload = (
        "".join(f"data: {line}\n\n" for line in body.splitlines())
        + "event: done\ndata: \n\n"
    )
    return StreamingResponse(
        iter([sse_payload]),
        media_type="text/event-stream",
    )


def _is_local_backend(run: Run) -> bool:
    """True when ``run`` executes on the local Prefect sentinel backend.

    Distinct from ``run.snakedispatch_job_id is None``: an HPC run has no job
    id yet either, for the brief window between dispatch and its wrapper
    flow's submit call actually landing (``tasks/run_flows.py``'s
    ``_mark_submitted``). A row whose backend was since deleted (SET NULL) has
    no way left to tell, so it falls through to whichever the job-id check
    already tells the caller — never local.
    """
    return run.backend is not None and run.backend.url == LOCAL_BACKEND_URL


# How often to poll the row while an HPC run has not yet reported a
# Snakedispatch job id. That window is normally a single network round trip
# (the wrapper flow's own submit call), not the remote job's runtime, so a
# short interval and no absolute timeout: a terminal row (a submit failure)
# always ends the wait regardless.
_HPC_SUBMIT_POLL_INTERVAL = 1.0


async def _await_hpc_job_id(run_id: uuid.UUID) -> uuid.UUID | None:
    """Poll until the row gets a Snakedispatch job id, or settles terminal.

    None means the row went terminal without ever getting one — a submit
    failure — so the caller falls back to the wrapper flow's own Prefect
    logs, which carry that failure's context. Each tick opens its own short
    session rather than holding one across the sleep.
    """
    while True:
        with new_session() as db:
            row = db.get(Run, run_id)
            if row is None:
                return None
            if row.snakedispatch_job_id is not None:
                return row.snakedispatch_job_id
            if row.status in TERMINAL_STATUSES:
                return None
        await asyncio.sleep(_HPC_SUBMIT_POLL_INTERVAL)


@router.get("/{run_id}/logs")
async def stream_run_logs(
    auth: Annotated[Authorized[Run], Depends(require_run("read"))],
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
    if settings.demo_mode:
        return _demo_run_logs(run, output_format)

    job_id = run.snakedispatch_job_id
    if not _is_local_backend(run) and job_id is None:
        job_id = await _await_hpc_job_id(run.id)

    if job_id is None:
        if output_format == "text":
            return StreamingResponse(
                prefect_log_text_stream(run.id), media_type="text/plain"
            )
        return StreamingResponse(
            prefect_log_sse(run.id), media_type="text/event-stream"
        )

    sd_client = backend_registry.require_client(run.backend_id)
    if output_format == "text":
        return StreamingResponse(
            sd_client.get_job_logs_text(str(job_id)),
            media_type="text/plain",
        )
    return StreamingResponse(
        sd_client.subscribe_job_logs(str(job_id)),
        media_type="text/event-stream",
    )


def _demo_run_workflow(run: Run) -> dict[str, Any]:
    """Serve a workflow fixture in demo mode, or an empty workflow if absent."""
    import json  # noqa: PLC0415  local: only the demo branch parses json

    fixture = settings.data_dir_path / "demo_workflows" / f"{run.id}.json"
    if fixture.exists():
        return cast("dict[str, Any]", json.loads(fixture.read_text()))
    return {"rules": [], "rulegraph": {"nodes": []}, "errors": []}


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
    """
    run = auth.model
    if settings.demo_mode:
        return _demo_run_workflow(run)

    if _is_local_backend(run):
        if run.project_id is not None:
            try:
                return local_run_workflow(run.project_id)
            except NoWorkflowDataError:
                pass
        raise HTTPException(404, "Workflow data not available for this run")

    if run.snakedispatch_job_id is None:
        raise HTTPException(404, "Workflow data not available for this run")
    client = backend_registry.require_client(run.backend_id)
    return client.get_job_workflow(str(run.snakedispatch_job_id))


@router.get("/{run_id}/outputs")
def list_run_outputs(
    auth: Annotated[Authorized[Run], Depends(require_run("read"))],
) -> list[OutputFileResponse]:
    """List output files, the live workdir tree of the run's project."""
    run = auth.model
    if run.project_id is None:
        return []
    return [
        OutputFileResponse(path=entry.path, size=entry.size)
        for entry in list_workdir(run.project_id)
    ]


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
    if run.project_id is None:
        raise HTTPException(404, "File not found")
    file_path = resolve_workdir_file(run.project_id, path)
    return file_download_response(file_path, path, output_format)


@router.post("/{run_id}/cancel")
def cancel_run(
    background_tasks: BackgroundTasks,
    auth: Annotated[Authorized[Run], Depends(require_run("modify"))],
    db: Annotated[Session, Depends(get_db)],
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

    if run.snakedispatch_job_id is not None:
        sd_client = backend_registry.require_client(run.backend_id)
        try:
            sd_client.cancel_job(str(run.snakedispatch_job_id))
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
    except Exception:  # noqa: BLE001 remote cancel is best-effort, the row still settles
        logger.warning("Prefect cancel failed for run %s", run.id, exc_info=True)
    if run.status not in TERMINAL_STATUSES:
        run.status = RunStatus.CANCELLED
        if run.completed_at is None:
            run.completed_at = _utcnow()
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
) -> MessageResponse:
    """Delete a run, cancel if still active, and delete the DB row."""
    run = auth.model
    run_id = str(run.id)
    message = delete_run_and_remote(run, db)

    logger.info(
        "Run removed",
        extra={
            "run_id": run_id,
            "user": auth.user.username,
        },
    )

    return MessageResponse(message=message)
