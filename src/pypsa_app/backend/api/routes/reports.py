"""Report CRUD.

Reports are their own resource rather than a field on a network: one may span
several networks, and the list a viewer sees is "the reports about network X",
which needs an index rather than a scan of blobs.
"""

import logging
from datetime import UTC
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from pypsa_app.backend.api.deps import (
    Authorized,
    can_read_report,
    get_db,
    load_networks,
    require_permission,
    require_report,
)
from pypsa_app.backend.models import Permission, Report, User, report_networks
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
    network_id: UUID | None = Query(None, description="Network the reports are about"),
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(Permission.NETWORKS_VIEW)),
) -> list[Report]:
    """Reports the caller may read, newest first. Scoped to a network if given."""
    query = select(Report).options(
        joinedload(Report.owner), joinedload(Report.networks)
    )
    if network_id is not None:
        query = query.join(
            report_networks, report_networks.c.report_id == Report.id
        ).where(report_networks.c.network_id == network_id)
    reports = db.scalars(query.order_by(Report.updated_at.desc())).unique().all()
    return [report for report in reports if can_read_report(user, report)]


@router.post("/", response_model=ReportResponse, status_code=201)
def create_report(
    body: ReportCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_permission(Permission.NETWORKS_MODIFY)),
) -> Report:
    """Create a report over one or more networks the caller can read.

    Omitting ``content`` asks for the default template — this endpoint is the
    template mechanism, so there is nothing else to keep in step with it.
    """
    load_networks(db, [str(nid) for nid in body.network_ids], user)

    content = body.content if body.content is not None else default_report_content()
    report = Report(
        user_id=user.id,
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
def get_report(auth: Authorized[Report] = Depends(require_report("read"))) -> Report:
    return auth.model


@router.put("/{report_id}", response_model=ReportResponse)
def save_report(
    body: ReportUpdate,
    auth: Authorized[Report] = Depends(require_report("modify")),
    db: Session = Depends(get_db),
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

    db.commit()
    db.refresh(report)
    return report


@router.delete("/{report_id}", response_model=MessageResponse)
def delete_report(
    auth: Authorized[Report] = Depends(require_report("modify")),
    db: Session = Depends(get_db),
) -> MessageResponse:
    db.delete(auth.model)
    db.commit()
    return MessageResponse(message="Report deleted")
