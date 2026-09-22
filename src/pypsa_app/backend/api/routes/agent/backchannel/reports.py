"""Agent report creation."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    require_editor,
)
from pypsa_app.backend.schemas.agent import (
    AgentReportCreate,
    AgentReportCreatedResponse,
)
from pypsa_app.backend.services import report as report_service
from pypsa_app.backend.services.agent.session_report import ensure_session_report

logger = logging.getLogger(__name__)

router = APIRouter()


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
    """
    user = context.user
    session = context.turn.session
    report = ensure_session_report(db, session, name=body.name)
    report = report_service.save_report(
        db, report, name=body.name, markdown=body.markdown
    )

    logger.info(
        "Agent report created",
        extra={"report_id": str(report.id), "created_by": user.username},
    )
    return AgentReportCreatedResponse(report_id=report.id, name=report.name)
