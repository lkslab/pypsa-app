"""Report CRUD.

The row is metadata plus a concurrency token; the markdown body lives in a
workdir file the caller only pays for when it's actually asked for
(`GET /{id}`, the 409 conflict body, and a save that touches the body).
"""

import logging
from datetime import UTC
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from pypsa_app.backend.api.deps import (
    Authorized,
    get_active_user,
    get_db,
    load_project,
    require_report,
    resolve_access,
)
from pypsa_app.backend.filters import FieldSpec, apply_filter_to_query, project_coercer
from pypsa_app.backend.models import Project, ProjectRole, Report, User, utcnow
from pypsa_app.backend.policy import effective_role, visible_projects_clause
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.report import (
    ReportCreate,
    ReportListItem,
    ReportResponse,
    ReportUpdate,
)
from pypsa_app.backend.services.project_workdir import (
    delete_report_file,
    write_report_file,
)
from pypsa_app.backend.services.report import report_list_item, report_response
from pypsa_app.backend.settings import settings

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
    visible_enabled = settings.sharing_instance_visible_enabled
    query = (
        select(Report)
        .join(Project, Report.project_id == Project.id)
        .options(joinedload(Report.project).selectinload(Project.members))
        .where(visible_projects_clause(user, instance_visible_enabled=visible_enabled))
    )
    query = apply_filter_to_query(
        query, filter_q, {"project": FieldSpec(Report.project_id, project_coercer)}
    )
    reports = db.scalars(query.order_by(Report.updated_at.desc())).unique().all()
    return [
        report_list_item(
            r,
            effective_role(user, r.project, instance_visible_enabled=visible_enabled),
        )
        for r in reports
    ]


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

    report = Report(project_id=body.project_id, name=body.name)
    db.add(report)
    db.commit()
    db.refresh(report)

    write_report_file(report.project, report.id, body.markdown)

    logger.info(
        "Report created",
        extra={"report_id": str(report.id), "created_by": user.username},
    )
    return report_response(report, access)


@router.get("/{report_id}")
def get_report(
    auth: Annotated[Authorized[Report], Depends(require_report())],
) -> ReportResponse:
    return report_response(auth.model, auth.access)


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
    report = auth.model

    # Stored naive-UTC, so a client that echoed the timestamp back with a zone
    # would otherwise never match and every save would 409.
    token = body.updated_at
    if token.tzinfo is not None:
        token = token.astimezone(UTC).replace(tzinfo=None)

    if token != report.updated_at:
        raise HTTPException(
            409,
            detail={
                "message": "This report changed since you opened it.",
                "report": report_response(report, auth.access).model_dump(mode="json"),
            },
        )

    if body.name is not None:
        report.name = body.name
    if body.markdown is not None:
        write_report_file(report.project, report.id, body.markdown)
    # Stamped by hand rather than relying on the ORM's onupdate: a markdown-only
    # save touches no mapped column, so no UPDATE (and no onupdate) would fire.
    report.updated_at = utcnow()

    db.commit()
    db.refresh(report)
    return report_response(report, auth.access)


@router.delete("/{report_id}")
def delete_report(
    auth: Annotated[Authorized[Report], Depends(require_report(ProjectRole.EDITOR))],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    report = auth.model
    delete_report_file(report.project, report.id)
    db.delete(report)
    db.commit()
    return MessageResponse(message="Report deleted")
