"""Workflow run routes."""

import logging
import urllib.parse
import uuid
from collections.abc import Sequence
from typing import Annotated, Any, Literal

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
from pypsa_app.backend.models import (
    Permission,
    Project,
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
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
from pypsa_app.backend.services.backend_registry import backend_registry
from pypsa_app.backend.services.callback import send_after_response
from pypsa_app.backend.services.config_deviations import compute_deviations
from pypsa_app.backend.services.config_snapshot import run_config_snapshot
from pypsa_app.backend.services.project_workdir import (
    has_workflow_clone,
    list_workdir,
    resolve_workdir_file,
)
from pypsa_app.backend.services.snakedispatch import SnakedispatchError
from pypsa_app.backend.services.snakedispatch_inprocess import LOCAL_BACKEND_NAME
from pypsa_app.backend.services.sync import (
    TERMINAL_STATUSES,
    delete_run_and_remote,
    list_runs_page,
    sync_run_from_job,
)
from pypsa_app.backend.services.workdir_git import show_file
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


_AS_IS = "registered projects run the working tree as-is"


def in_place_workdir(project: Project, backend: SnakedispatchBackend) -> dict[str, Any]:
    """The submit-payload workdir for a registered project, or refuse the run.

    A registered project's workdir is a directory the user owns, which the run
    executes exactly as it stands. An absolute path on this machine means
    nothing to a remote executor, and a directory that moved out from under us
    cannot be run at all. Shared with the agent backchannel's run endpoint.
    """
    if backend.name != LOCAL_BACKEND_NAME:
        raise HTTPException(
            422, "registered projects can only run on the local backend"
        )
    if not has_workflow_clone(project):
        raise HTTPException(409, f"project directory unavailable: {project.path}")
    return {"workdir_path": project.path}


def _guard_tree_edits(body: RunCreate) -> None:
    """Refuse request fields that would move or write into the user's checkout.

    Pinning a workflow, checking out a ref and injecting files all mean touching
    a tree that is the user's to change, not ours.
    """
    if body.workflow is not None:
        raise HTTPException(422, f"{_AS_IS}; drop workflow")
    if body.git_ref is not None:
        raise HTTPException(422, f"{_AS_IS}; drop git_ref")
    if body.extra_files is not None:
        raise HTTPException(
            422, f"{_AS_IS}; drop extra_files and write them into the directory"
        )


@router.post("/", status_code=201)
def create_run(
    body: RunCreate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission(Permission.RUNS_MODIFY))],
) -> RunResponse:
    """Submit a new run inside its project's workdir.

    A provisioned project runs a keyed clone of its pinned workflow; a
    registered one runs the user's own checkout in place.
    """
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

    if project.path is not None:
        _guard_tree_edits(body)
        # The tree is the payload: snakedispatch runs this path in place, and
        # `workflow` rides along as the provenance the run records.
        workflow = project.path
        workdir: dict[str, Any] = in_place_workdir(project, backend)
    else:
        _guard_ref(project, body.git_ref)
        workflow = _pin_workflow(project, body.workflow)
        workdir = {"workdir_key": str(project.id)}

    payload: dict[str, Any] = {
        "workflow": workflow,
        **workdir,
        "configfile": body.configfile,
        "snakemake_args": body.snakemake_args,
        "extra_files": body.extra_files,
        "env_vars": body.env_vars,
    }
    payload = {k: v for k, v in payload.items() if v is not None}

    client = backend_registry.require_client(backend.id)
    result = client.submit_job(payload)

    config_snapshot = run_config_snapshot(
        project,
        result.get("workflow", workflow),
        result.get("configfile", body.configfile),
        body.git_ref,
    )

    run = Run(
        # Snakedispatch sends the id as a JSON string; the column is a real UUID,
        # which SQLite's type processor rejects (postgres coerces it silently).
        job_id=uuid.UUID(result["job_id"]),
        user_id=user.id,
        backend_id=backend.id,
        project_id=project.id,
        workflow=result.get("workflow", workflow),
        configfile=result.get("configfile", body.configfile),
        snakemake_args=body.snakemake_args,
        extra_files=body.extra_files,
        callback_url=str(body.callback_url) if body.callback_url else None,
        visibility=body.visibility,
        config_snapshot=config_snapshot,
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
    background_tasks: BackgroundTasks,
    auth: Annotated[Authorized[Run], Depends(require_run("read"))],
    db: Annotated[Session, Depends(get_db)],
) -> RunResponse:
    """Get run detail."""
    run = auth.model
    # Sync from Snakedispatch if not in terminal state
    if run.status not in TERMINAL_STATUSES:
        client = backend_registry.get_client(run.backend_id)
        if client:
            try:
                job = client.get_job(str(run.job_id))
                callback_due = sync_run_from_job(run, job, db)
                db.commit()
                if callback_due:
                    send_after_response(background_tasks, run)
            except SnakedispatchError:
                logger.warning("Run sync failed for %s", run.job_id, exc_info=True)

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


@router.get("/{run_id}/logs")
def stream_run_logs(
    auth: Annotated[Authorized[Run], Depends(require_run("read"))],
    output_format: Annotated[
        Literal["text"] | None,
        Query(alias="format", description="'text' for plain text logs"),
    ] = None,
) -> StreamingResponse:
    """Stream live logs via SSE, or plain text with ?format=text."""
    run = auth.model
    sd_client = backend_registry.require_client(run.backend_id)
    if output_format == "text":
        return StreamingResponse(
            sd_client.get_job_logs_text(str(run.job_id)),
            media_type="text/plain",
        )
    return StreamingResponse(
        sd_client.subscribe_job_logs(str(run.job_id)),
        media_type="text/event-stream",
    )


@router.get("/{run_id}/workflow")
def get_run_workflow(
    auth: Annotated[Authorized[Run], Depends(require_run("read"))],
) -> dict[str, Any]:
    """Get workflow metadata (DAG, rules, jobs, errors) for a run."""
    run = auth.model
    client = backend_registry.require_client(run.backend_id)
    return client.get_job_workflow(str(run.job_id))


@router.get("/{run_id}/outputs")
def list_run_outputs(
    auth: Annotated[Authorized[Run], Depends(require_run("read"))],
) -> list[OutputFileResponse]:
    """List output files, the live workdir tree of the run's project."""
    run = auth.model
    if run.project is None:
        return []
    return [
        OutputFileResponse(path=entry.path, size=entry.size)
        for entry in list_workdir(run.project)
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
    if run.project is None:
        raise HTTPException(404, "File not found")
    file_path = resolve_workdir_file(run.project, path)
    return file_download_response(file_path, path, output_format)


@router.post("/{run_id}/cancel")
def cancel_run(
    background_tasks: BackgroundTasks,
    auth: Annotated[Authorized[Run], Depends(require_run("modify"))],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Cancel a running run. Keeps the record visible."""
    run = auth.model

    sd_client = backend_registry.require_client(run.backend_id)
    try:
        result = sd_client.cancel_job(str(run.job_id))
        callback_due = sync_run_from_job(run, result, db)
        db.commit()
        if callback_due:
            send_after_response(background_tasks, run)
    except SnakedispatchError as e:
        if e.status_code in (404, 409):
            if run.status not in TERMINAL_STATUSES:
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


@router.delete("/{run_id}")
def delete_run(
    auth: Annotated[Authorized[Run], Depends(require_run("modify"))],
    db: Annotated[Session, Depends(get_db)],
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
