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
from pypsa_app.backend.models import Report
from pypsa_app.backend.schemas.agent import (
    AgentReportCreate,
    AgentReportCreatedResponse,
)
from pypsa_app.backend.services.project_workdir import write_report_file

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/reports", status_code=201)
def create_agent_report(
    body: AgentReportCreate,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
) -> AgentReportCreatedResponse:
    """Save agent markdown as a regular report, filed where the session is.

    A report the agent writes belongs to the same project as the chat that
    asked for it, so it reads like the rest of the project's work. The
    markdown is stored verbatim, headings and directives untouched.
    """
    user = context.user
    project = context.project
    report = Report(project_id=project.id, name=body.name)
    db.add(report)
    db.commit()
    db.refresh(report)

    write_report_file(project, report.id, body.markdown)

    logger.info(
        "Agent report created",
        extra={"report_id": str(report.id), "created_by": user.username},
    )
    return AgentReportCreatedResponse(report_id=report.id, name=report.name)
