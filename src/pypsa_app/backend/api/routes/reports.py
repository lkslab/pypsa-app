"""Report CRUD.

Reports are their own resource rather than a field on a network: one may span
several networks, and the list a viewer sees is "the reports about network X",
which needs an index rather than a scan of blobs.
"""

import logging
from datetime import UTC
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from pypsa_app.backend.api.deps import (
    UNSET,
    Authorized,
    can_read_report,
    get_db,
    load_networks,
    load_project,
    require_permission,
    require_report,
    resolve_project_assignment,
)
from pypsa_app.backend.filters import FieldSpec, apply_filter_to_query, project_coercer
from pypsa_app.backend.models import (
    Network,
    Permission,
    Report,
    User,
    report_networks,
)
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.report import (
    ReportCreate,
    ReportResponse,
    ReportUpdate,
)
from pypsa_app.backend.services.report import default_report_content

router = APIRouter()
logger = logging.getLogger(__name__)


def _write_networks(db: Session, report: Report, network_ids: list[UUID]) -> None:
    """Replace a report's association rows, keeping the caller's order as position.

    A plain secondary relationship cannot fill ``position``, so the rows are
    written by hand.
    """
    db.execute(report_networks.delete().where(report_networks.c.report_id == report.id))
    if network_ids:
        db.execute(
            report_networks.insert(),
            [
                {"report_id": report.id, "network_id": nid, "position": i}
                for i, nid in enumerate(network_ids)
            ],
        )


@router.get("/", response_model=list[ReportResponse])
def list_reports(
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission(Permission.NETWORKS_VIEW))],
    network_id: Annotated[
        UUID | None, Query(description="Network the reports are about")
    ] = None,
    filter_q: Annotated[str | None, Query(description="JSON filter AST")] = None,
) -> list[Report]:
    """Reports the caller may read, newest first. Scoped to a network if given."""
    # can_read_report reads both projects per row, the report's and each
    # network's, so they are loaded up front rather than one query at a time.
    query = select(Report).options(
        joinedload(Report.owner),
        joinedload(Report.project),
        joinedload(Report.networks).joinedload(Network.project),
    )
    if network_id is not None:
        query = query.join(
            report_networks, report_networks.c.report_id == Report.id
        ).where(report_networks.c.network_id == network_id)
    query = apply_filter_to_query(
        query, filter_q, {"project": FieldSpec(Report.project_id, project_coercer)}
    )
    reports = db.scalars(query.order_by(Report.updated_at.desc())).unique().all()
    return [report for report in reports if can_read_report(user, report)]


@router.post("/", response_model=ReportResponse, status_code=201)
def create_report(
    body: ReportCreate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_permission(Permission.NETWORKS_MODIFY))],
) -> Report:
    """Create a report in a project the caller owns, over networks they can read.

    Omitting ``content`` asks for the default template — this endpoint is the
    template mechanism, so there is nothing else to keep in step with it.
    """
    load_networks(db, [str(nid) for nid in body.network_ids], user)

    # The owner's own project, since the project decides the report's visibility.
    # 404 on missing or refused, so a probe cannot tell them apart.
    project = load_project(db, body.project_id)
    if project is None or project.user_id != user.id:
        raise HTTPException(404, "Project not found")

    content = body.content if body.content is not None else default_report_content()
    report = Report(
        user_id=user.id,
        project_id=project.id,
        name=body.name,
        content=content.model_dump(mode="json"),
    )
    db.add(report)
    db.flush()

    _write_networks(db, report, body.network_ids)
    db.commit()
    db.refresh(report)

    logger.info(
        "Report created",
        extra={"report_id": str(report.id), "created_by": user.username},
    )
    return report


@router.get("/{report_id}", response_model=ReportResponse)
def get_report(
    auth: Annotated[Authorized[Report], Depends(require_report("read"))],
) -> Report:
    return auth.model


@router.put("/{report_id}", response_model=ReportResponse)
def save_report(
    body: ReportUpdate,
    auth: Annotated[Authorized[Report], Depends(require_report("modify"))],
    db: Annotated[Session, Depends(get_db)],
) -> Report:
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
                "report": ReportResponse.model_validate(report).model_dump(mode="json"),
            },
        )

    if body.name is not None:
        report.name = body.name
    if body.content is not None:
        report.content = body.content.model_dump(mode="json")
    if body.network_ids is not None:
        load_networks(db, [str(nid) for nid in body.network_ids], auth.user)
        _write_networks(db, report, body.network_ids)

    project = resolve_project_assignment(db, auth.user, report.user_id, body)
    if project is not UNSET:
        report.project_id = project

    db.commit()
    db.refresh(report)
    return report


@router.delete("/{report_id}")
def delete_report(
    auth: Annotated[Authorized[Report], Depends(require_report("modify"))],
    db: Annotated[Session, Depends(get_db)],
) -> MessageResponse:
    db.delete(auth.model)
    db.commit()
    return MessageResponse(message="Report deleted")
