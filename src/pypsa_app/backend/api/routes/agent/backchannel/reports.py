"""Agent report read and save, the assistant's own side of the report a
project editor may also have open."""

import logging
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    require_editor,
)
from pypsa_app.backend.schemas.agent import (
    AgentReportCreate,
    AgentReportCreatedResponse,
    AgentReportResponse,
)
from pypsa_app.backend.services import report as report_service
from pypsa_app.backend.services.agent.errors import NoSessionReportError
from pypsa_app.backend.services.agent.session_report import (
    ensure_session_report,
    session_report,
)
from pypsa_app.backend.services.projects.workdir import read_report_file

if TYPE_CHECKING:
    from pypsa_app.backend.models import Report

logger = logging.getLogger(__name__)

router = APIRouter()


def _report_response(report: "Report") -> AgentReportResponse:
    return AgentReportResponse(
        report_id=report.id,
        name=report.name,
        markdown=read_report_file(report.project, report.id),
        updated_at=report.updated_at,
    )


@router.get("/reports")
def get_agent_report(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
) -> AgentReportResponse:
    """Read the session's bound report, markdown plus the ``updated_at``
    token a later ``POST`` must echo back."""
    report = session_report(db, context.turn.session)
    if report is None:
        raise NoSessionReportError
    return _report_response(report)


@router.post("/reports", status_code=201)
def create_agent_report(
    body: AgentReportCreate,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
) -> AgentReportCreatedResponse:
    """Save agent markdown as the session's own report, filed where the session is.

    One report per session, created lazily on the first call and updated by
    every later one, so calling this twice in a session updates the same
    report instead of creating a second one. The markdown is stored verbatim,
    headings and directives untouched.

    Once the session has a report, ``updated_at`` must match its current
    value, the same optimistic-concurrency check the report PUT route uses.
    A missing or stale token 409s with the current report instead of
    overwriting it, so the assistant adopts an open editor's save through
    the same path the editor itself would hit.
    """
    user = context.user
    session = context.turn.session
    report = session_report(db, session)
    if report is not None and (
        body.updated_at is None
        or not report_service.is_current(report, body.updated_at)
    ):
        raise HTTPException(
            409,
            detail={
                "message": "The report changed since you read it.",
                "report": _report_response(report).model_dump(mode="json"),
            },
        )

    report = ensure_session_report(db, session, name=body.name)
    report = report_service.save_report(
        db, report, name=body.name, markdown=body.markdown
    )

    logger.info(
        "Agent report created",
        extra={"report_id": str(report.id), "created_by": user.username},
    )
    return AgentReportCreatedResponse(report_id=report.id, name=report.name)
