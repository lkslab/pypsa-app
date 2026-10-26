"""Report CRUD.

The row is metadata plus a concurrency token. The markdown body lives in a
workdir file the caller only pays for when it's actually asked for
(`GET /{id}`, the 409 conflict body, and a save that touches the body).
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    Authorized,
    get_active_user,
    get_db,
    require_report,
    resolve_body_project,
)
from pypsa_app.backend.models import Report, User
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
    access = resolve_body_project(db, user, body.project_id, request=request)
    report = report_service.create_report(db, access, body.name, body.markdown)

    logger.info(
        "Report created",
        extra={"report_id": str(report.id), "created_by": user.username},
    )
    return report_service.report_response(report, access)


@router.get("/{report_id}")
def get_report(
    auth: Annotated[Authorized[Report], Depends(require_report)],
) -> ReportResponse:
    return report_service.report_response(auth.model, auth.access)


@router.put("/{report_id}")
def save_report(
    body: ReportUpdate,
    auth: Annotated[Authorized[Report], Depends(require_report)],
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
def delete_report(
    auth: Annotated[Authorized[Report], Depends(require_report)],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    return report_service.delete_report(db, auth.access, auth.model)


# ---------------------------------------------------------------------------
# Cell runs
# ---------------------------------------------------------------------------


@router.post("/{report_id}/run", status_code=202)
def start_report_run(
    body: ReportRunStart,
    auth: Annotated[Authorized[Report], Depends(require_report)],
    db: Annotated[Session, Depends(get_db)],
) -> ReportRun:
    return report_runs.start_run(db, auth.access, auth.model, body.upto)


@router.post("/{report_id}/run/stop")
def stop_report_run(
    auth: Annotated[Authorized[Report], Depends(require_report)],
    db: Annotated[Session, Depends(get_db)],
) -> ReportOutputs:
    return report_runs.stop_run(db, auth.access, auth.model)


@router.get("/{report_id}/outputs")
def get_report_outputs(
    auth: Annotated[Authorized[Report], Depends(require_report)],
    db: Annotated[Session, Depends(get_db)],
) -> ReportOutputs:
    return report_runs.load_outputs(db, auth.model)


@router.delete("/{report_id}/outputs")
def delete_report_outputs(
    auth: Annotated[Authorized[Report], Depends(require_report)],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    return report_runs.clear_outputs(db, auth.access, auth.model)
