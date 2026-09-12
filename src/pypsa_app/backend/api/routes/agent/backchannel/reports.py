"""Agent report creation."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.models import Project, Report
from pypsa_app.backend.schemas.agent import (
    AgentReportCreate,
    AgentReportCreatedResponse,
)
from pypsa_app.backend.services.agent.report import markdown_to_report_content
from pypsa_app.backend.services.project import ensure_personal_project

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/reports", status_code=201)
def create_agent_report(
    body: AgentReportCreate,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentReportCreatedResponse:
    """Save agent markdown as a regular report, filed where the session is.

    A report the agent writes belongs to the same project as the chat that
    asked for it, so it reads like the rest of the project's work. A session
    outside any project falls back to the caller's personal one, same as an
    upload with no ``project_id``.
    """
    user = context.user
    session_project_id = context.turn.session.project_id
    project = (
        db.get(Project, session_project_id) if session_project_id is not None else None
    )
    if project is None:
        project = ensure_personal_project(db, user)
    content = markdown_to_report_content(body.markdown)
    report = Report(
        user_id=user.id,
        project_id=project.id,
        name=body.name,
        content=content.model_dump(mode="json"),
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    logger.info(
        "Agent report created",
        extra={"report_id": str(report.id), "created_by": user.username},
    )
    return AgentReportCreatedResponse(report_id=report.id, name=report.name)
