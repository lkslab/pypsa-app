"""Report CRUD.

The row is metadata plus a concurrency token. The markdown body lives in a
workdir file the caller only pays for when it's actually asked for
(`GET /{id}`, the 409 conflict body, and a save that touches the body).
"""

import logging
import uuid
from typing import Annotated, cast

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from agent_contract.schemas import PushAck, PushBatch
from pypsa_app.backend.api.deps import (
    Authorized,
    get_active_user,
    get_db,
    get_report_run_registry,
    load_project,
    require_report,
    require_report_run_credential,
    resolve_access,
)
from pypsa_app.backend.auth.credentials import REPORT_RUN_CREDENTIAL_ROUTE
from pypsa_app.backend.models import Project, ProjectRole, Report, User
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.report import (
    ReportCreate,
    ReportListItem,
    ReportOutputs,
    ReportResponse,
    ReportRun,
    ReportRunStart,
    ReportUpdate,
)
from pypsa_app.backend.services.reports import cell_runs as report_runs
from pypsa_app.backend.services.reports import report as report_service
from pypsa_app.backend.services.reports.cell_runs import ReportRunRegistry
from pypsa_app.backend.services.reports.run_push import ingest_report_push

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/")
def list_reports(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    filter_q: Annotated[str | None, Query(description="JSON filter AST")] = None,
) -> list[ReportListItem]:
    """Reports visible to the caller, newest first. No file reads: a list
    never carries the markdown body.
    """
    return report_service.list_visible_reports(db, user, filter_q)


@router.post("/", status_code=201)
def create_report(
    body: ReportCreate,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> ReportResponse:
    """Create a report in a project the caller can edit."""
    project = load_project(db, body.project_id)
    access = resolve_access(
        user,
        project,
        ProjectRole.EDITOR,
        not_found="Project not found",
        request=request,
    )

    # resolve_access already raised if project is None, so this cast is safe.
    project = cast("Project", project)
    report = report_service.create_report(db, project, body.name, body.markdown)

    logger.info(
        "Report created",
        extra={"report_id": str(report.id), "created_by": user.username},
    )
    return report_service.report_response(report, access)


@router.get("/{report_id}")
def get_report(
    auth: Annotated[Authorized[Report], Depends(require_report())],
) -> ReportResponse:
    return report_service.report_response(auth.model, auth.access)


@router.put("/{report_id}")
def save_report(
    body: ReportUpdate,
    auth: Annotated[Authorized[Report], Depends(require_report(ProjectRole.EDITOR))],
    db: Annotated[Session, Depends(get_db)],
) -> ReportResponse:
    """Save a report, refusing a write based on a version someone else replaced.

    The 409 carries the current report, so the client can show what it lost to
    rather than only that it lost.
    """

    return report_service.save_report_checked(
        db,
        auth.model,
        auth.access,
        expected=body.updated_at,
        name=body.name,
        markdown=body.markdown,
    )


@router.delete("/{report_id}")
async def delete_report(
    auth: Annotated[Authorized[Report], Depends(require_report(ProjectRole.EDITOR))],
    db: Annotated[Session, Depends(get_db)],
    registry: Annotated[ReportRunRegistry, Depends(get_report_run_registry)],
) -> MessageResponse:
    await report_service.delete_report(db, auth.model, registry)
    return MessageResponse(message="Report deleted")


# ---------------------------------------------------------------------------
# Cell runs
# ---------------------------------------------------------------------------


@router.post("/{report_id}/run", status_code=202)
async def start_report_run(
    body: ReportRunStart,
    auth: Annotated[Authorized[Report], Depends(require_report(ProjectRole.EDITOR))],
    db: Annotated[Session, Depends(get_db)],
    registry: Annotated[ReportRunRegistry, Depends(get_report_run_registry)],
) -> ReportRun:
    return await report_runs.start_run(
        db,
        auth.model,
        auth.model.project,
        registry,
        body.upto,
        user_id=str(auth.user.id),
    )


@router.post("/{report_id}/run/stop")
async def stop_report_run(
    auth: Annotated[Authorized[Report], Depends(require_report(ProjectRole.EDITOR))],
    registry: Annotated[ReportRunRegistry, Depends(get_report_run_registry)],
) -> ReportOutputs:
    return await report_runs.stop_run(auth.model, auth.model.project, registry)


@router.get("/{report_id}/outputs")
def get_report_outputs(
    auth: Annotated[Authorized[Report], Depends(require_report())],
) -> ReportOutputs:
    return report_runs.load_outputs(auth.model.project, auth.model.id)


@router.delete("/{report_id}/outputs")
async def delete_report_outputs(
    auth: Annotated[Authorized[Report], Depends(require_report(ProjectRole.EDITOR))],
    registry: Annotated[ReportRunRegistry, Depends(get_report_run_registry)],
) -> MessageResponse:
    await report_runs.clear_outputs(auth.model, auth.model.project, registry)
    return MessageResponse(message="Report outputs cleared")


@router.post(
    "/{report_id}/runs/{run_id}/push",
    openapi_extra=REPORT_RUN_CREDENTIAL_ROUTE,
    dependencies=[Depends(require_report_run_credential)],
)
def push_report_run_events(
    report_id: uuid.UUID, run_id: uuid.UUID, batch: PushBatch
) -> PushAck:
    """Take a batch of a report run's cell events from its agent job.

    Only the credential minted for this run may call it.
    """
    return ingest_report_push(report_id, run_id, batch)
