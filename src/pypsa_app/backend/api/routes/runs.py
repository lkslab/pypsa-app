"""Workflow run routes."""

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import PlainTextResponse, Response, StreamingResponse
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    Authorized,
    get_active_user,
    get_db,
    require_run,
    resolve_body_project,
)
from pypsa_app.backend.api.streaming import file_download_response
from pypsa_app.backend.models import Run, User
from pypsa_app.backend.schemas.backend import BackendPublicResponse
from pypsa_app.backend.schemas.common import FilteredListParams, MessageResponse
from pypsa_app.backend.schemas.run import (
    ConfigDeviationsResponse,
    RunCreate,
    RunJobsResponse,
    RunListResponse,
    RunResponse,
)
from pypsa_app.backend.services.monitor_subjects import armed_subject_ids
from pypsa_app.backend.services.projects.workdir import workdir_file
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.services.runs.access import user_backends
from pypsa_app.backend.services.runs.config_deviations import run_config_deviations
from pypsa_app.backend.services.runs.config_snapshot import read_config_snapshot
from pypsa_app.backend.services.runs.dispatch import (
    RunCreateParams,
    dispatch_run,
    resolve_run_target,
)
from pypsa_app.backend.services.runs.logs import (
    console_json_bytes,
    console_sse,
    console_text,
)
from pypsa_app.backend.services.runs.queries import list_runs_page, run_response
from pypsa_app.backend.services.runs.record import jobs_response

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/backends")
def list_user_backends(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> list[BackendPublicResponse]:
    """Return the backends available to the current user."""
    return user_backends(db, user)


@router.post("/", status_code=201)
async def create_run(
    body: RunCreate,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> RunResponse:
    """Queue a run in its project's workdir, needing EDITOR on ``body.project_id``.

    Inserts the QUEUED row and its ``run`` job together, a worker claims the job.
    """
    access = resolve_body_project(db, user, body.project_id, request=request)

    backend, workflow = resolve_run_target(
        db,
        access=access,
        backend_id=body.backend_id,
    )

    params = RunCreateParams(
        workflow=workflow,
        configfile=body.configfile,
        snakemake_args=body.snakemake_args,
        pull=body.pull,
        callback_url=str(body.callback_url) if body.callback_url else None,
    )
    run = await dispatch_run(db, access=access, backend=backend, params=params)

    logger.info(
        "Run created",
        extra={
            "run_id": str(run.id),
            "user": user.username,
            "backend": backend.name,
        },
    )
    return run_response(db, run, access)


@router.get("/")
def list_runs(
    filters: Annotated[FilteredListParams, Query()],
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> RunListResponse:
    """List runs visible to the current user."""
    return list_runs_page(db, user, filters)


@router.get("/{run_id}")
def get_run(
    auth: Annotated[Authorized[Run], Depends(require_run)],
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> RunResponse:
    """Get run detail, read straight off the row."""
    monitored = auth.model.id in armed_subject_ids(
        db, user=user, subject_ids=[auth.model.id]
    )
    return run_response(db, auth.model, auth.access, monitored=monitored)


@router.get("/{run_id}/jobs")
def get_run_jobs(
    auth: Annotated[Authorized[Run], Depends(require_run)],
    db: Annotated[Session, Depends(get_db)],
) -> RunJobsResponse:
    """Every ``run_jobs`` row for this run, plus per-rule aggregates and the DAG.

    One query over the projected rows (``services/runs/record.py``), identical
    for a live and a finished run.
    """
    return jobs_response(db, auth.model)


@router.get("/{run_id}/config", response_class=PlainTextResponse)
def get_run_config(
    auth: Annotated[Authorized[Run], Depends(require_run)],
) -> PlainTextResponse:
    """Return the config file snapshot captured when the run was created."""
    return PlainTextResponse(read_config_snapshot(auth.model))


@router.get("/{run_id}/config/deviations")
def get_run_config_deviations(
    auth: Annotated[Authorized[Run], Depends(require_run)],
) -> ConfigDeviationsResponse:
    """How the run's frozen config deviates from the workflow's stock default.

    The user side is the run's frozen snapshot, the default side is read from
    the project's pinned commit, so the baseline never moves under later edits.
    """
    return run_config_deviations(auth.model)


@router.get(
    "/{run_id}/logs",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "SSE of tagged lines, plain text, or a JSON array of lines",
            "content": {
                "application/json": {
                    "schema": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "n": {"type": "integer"},
                                "text": {"type": "string"},
                                "job": {"type": ["integer", "null"]},
                                "error": {"type": "boolean"},
                            },
                            "required": ["n", "text", "job", "error"],
                        },
                    }
                },
            },
        }
    },
)
async def stream_run_logs(
    auth: Annotated[Authorized[Run], Depends(require_run)],
    output_format: Annotated[
        Literal["text", "json"] | None,
        Query(
            alias="format",
            description="'text' for plain text logs, 'json' for a tagged snapshot",
        ),
    ] = None,
) -> Response:
    """Stream the run's console log via SSE of tagged lines, plain text with
    ?format=text, or a one-shot array of tagged lines with ?format=json.

    A run that has not launched yet streams an empty file until its row turns terminal
    or lines land.
    """
    run_id = auth.model.id
    if output_format == "json":
        return Response(await console_json_bytes(run_id), media_type="application/json")
    if output_format == "text":
        return StreamingResponse(console_text(run_id), media_type="text/plain")
    return StreamingResponse(console_sse(run_id), media_type="text/event-stream")


@router.get("/{run_id}/outputs/{path:path}")
async def download_run_output(
    path: Annotated[str, PathParam(description="File path relative to work directory")],
    auth: Annotated[Authorized[Run], Depends(require_run)],
    db: Annotated[Session, Depends(get_db)],
    output_format: Annotated[
        Literal["text"] | None,
        Query(alias="format", description="'text' for inline plain text"),
    ] = None,
) -> StreamingResponse:
    """Download an output file, or display inline with ?format=text.

    Reads the project's current files, not a snapshot of this run. A file that lives
    only on a compute backend is fetched first when small. Otherwise the answer is an
    error body with `state`, `size` and `source`: 409 remote or live, 413 too_large,
    404 missing.
    """
    run = auth.model
    file_path = await workdir_file(db, run.project, path)
    return file_download_response(file_path, path, output_format)


@router.post("/{run_id}/cancel")
def cancel_run(
    background_tasks: BackgroundTasks,
    auth: Annotated[Authorized[Run], Depends(require_run)],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Cancel a run, keeping its record visible. Needs the EDITOR role.

    A run a worker holds only gets the cancel flag and reports ``cancelling`` until the
    worker settles it.
    """
    run = auth.model
    response = control.cancel_and_follow_up(
        db, auth.access, run, add_task=background_tasks.add_task
    )

    logger.info(
        "Run cancelled",
        extra={
            "run_id": str(run.id),
            "user": auth.user.username,
        },
    )

    return response


@router.delete("/{run_id}")
async def delete_run(
    background_tasks: BackgroundTasks,
    auth: Annotated[Authorized[Run], Depends(require_run)],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    """Delete a run: settle it CANCELLED if still active, then remove the row.

    A run settled here sends its completion callback (status ``CANCELLED``) after the
    response, so the row may already be gone when the listener receives it.
    """
    run = auth.model
    run_id = str(run.id)
    response = await control.delete_run(
        db, auth.access, run, add_task=background_tasks.add_task
    )

    logger.info(
        "Run removed",
        extra={
            "run_id": run_id,
            "user": auth.user.username,
        },
    )

    return response
