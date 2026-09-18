"""Report CRUD.

Reports are their own resource rather than a field on a network: one may span
several networks, and the list a viewer sees is "the reports about network X",
which needs an index rather than a scan of blobs.
"""

import logging
from datetime import UTC
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from pypsa_app.backend.api.deps import (
    Authorized,
    get_active_user,
    get_db,
    load_networks,
    load_project,
    require_report,
    resolve_access,
)
from pypsa_app.backend.filters import FieldSpec, apply_filter_to_query, project_coercer
from pypsa_app.backend.models import (
    Project,
    ProjectRole,
    Report,
    User,
    report_networks,
)
from pypsa_app.backend.policy import effective_role, visible_projects_clause
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.report import (
    ReportCreate,
    ReportResponse,
    ReportUpdate,
)
from pypsa_app.backend.services.report import (
    default_report_content,
    report_response,
    set_report_networks,
)
from pypsa_app.backend.settings import settings

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/")
def list_reports(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    network_id: Annotated[
        UUID | None, Query(description="Network the reports are about")
    ] = None,
    filter_q: Annotated[str | None, Query(description="JSON filter AST")] = None,
) -> list[ReportResponse]:
    """Reports visible to the caller, newest first. Scoped to a network if given.

    Visibility follows only the report's own project, not the networks it
    references.
    """
    visible_enabled = settings.sharing_instance_visible_enabled
    query = (
        select(Report)
        .join(Project, Report.project_id == Project.id)
        .options(
            joinedload(Report.project).selectinload(Project.members),
            joinedload(Report.networks),
        )
        .where(visible_projects_clause(user, instance_visible_enabled=visible_enabled))
    )
    if network_id is not None:
        query = query.join(
            report_networks, report_networks.c.report_id == Report.id
        ).where(report_networks.c.network_id == network_id)
    query = apply_filter_to_query(
        query, filter_q, {"project": FieldSpec(Report.project_id, project_coercer)}
    )
    reports = db.scalars(query.order_by(Report.updated_at.desc())).unique().all()
    return [
        report_response(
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
    """Create a report in a project the caller can edit, over networks they can view.

    Omitting ``content`` asks for the default template — this endpoint is the
    template mechanism, so there is nothing else to keep in step with it.
    """
    load_networks(db, [str(nid) for nid in body.network_ids], user)

    project = load_project(db, body.project_id)
    access = resolve_access(
        user,
        project,
        ProjectRole.EDITOR,
        not_found="Project not found",
        request=request,
    )

    content = body.content if body.content is not None else default_report_content()
    report = Report(
        project_id=body.project_id,
        name=body.name,
        content=content.model_dump(mode="json"),
    )
    db.add(report)
    db.flush()

    set_report_networks(db, report, body.network_ids)
    db.commit()
    db.refresh(report)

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
    if body.content is not None:
        report.content = body.content.model_dump(mode="json")
    if body.network_ids is not None:
        load_networks(db, [str(nid) for nid in body.network_ids], auth.user)
        set_report_networks(db, report, body.network_ids)

    db.commit()
    db.refresh(report)
    return report_response(report, auth.access)


@router.delete("/{report_id}")
def delete_report(
    auth: Annotated[Authorized[Report], Depends(require_report(ProjectRole.EDITOR))],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    db.delete(auth.model)
    db.commit()
    return MessageResponse(message="Report deleted")
