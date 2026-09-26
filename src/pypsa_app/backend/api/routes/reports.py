"""Report CRUD.

The row is metadata plus a concurrency token. The markdown body lives in a
workdir file the caller only pays for when it's actually asked for
(`GET /{id}`, the 409 conflict body, and a save that touches the body).
"""

import logging
from typing import Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from pypsa_app.backend.api.deps import (
    Authorized,
    get_active_user,
    get_db,
    get_report_run_registry,
    load_project,
    require_report,
    resolve_access,
)
from pypsa_app.backend.filters import FieldSpec, apply_filter_to_query, project_coercer
from pypsa_app.backend.models import Project, ProjectRole, Report, User
from pypsa_app.backend.policy import effective_role, visible_projects_clause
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
from pypsa_app.backend.services import report as report_service
from pypsa_app.backend.services import report_runs
from pypsa_app.backend.services.report_runs import ReportRunRegistry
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
        report_service.report_list_item(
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
    report = auth.model

    if not report_service.is_current(report, body.updated_at):
        raise HTTPException(
            409,
            detail={
                "message": "This report changed since you opened it.",
                "report": report_service.report_response(
                    report, auth.access
                ).model_dump(mode="json"),
            },
        )

    report = report_service.save_report(
        db, report, name=body.name, markdown=body.markdown
    )
    return report_service.report_response(report, auth.access)


@router.delete("/{report_id}")
async def delete_report(
    auth: Annotated[Authorized[Report], Depends(require_report(ProjectRole.EDITOR))],
    db: Annotated[Session, Depends(get_db)],
    registry: Annotated[ReportRunRegistry, Depends(get_report_run_registry)],
) -> MessageResponse:
    # Cancel a live run first, so its background task never writes a sidecar
    # for a report whose row (and project) may be gone by the time it runs.
    await registry.cancel(auth.model.id, mark="stopped")
    report_service.delete_report(db, auth.model)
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
