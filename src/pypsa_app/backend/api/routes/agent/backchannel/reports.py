"""Agent report read, edit and save, the assistant's own side of the report a
project editor may also have open."""

import logging
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.backchannel_deps import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.kernel.workdir import read_report_file
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.policy import require
from pypsa_app.backend.schemas.agent import (
    AgentReportEdit,
    AgentReportResponse,
    AgentReportSave,
    AgentReportSaved,
)
from pypsa_app.backend.services.agent.errors import NoSessionReportError
from pypsa_app.backend.services.agent.session_report import (
    edit_session_report,
    save_session_report,
    session_report,
)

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
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentReportResponse:
    """Read the session's bound report, markdown plus the ``updated_at``
    token a later ``POST`` must echo back."""
    require(context.access, ProjectRole.EDITOR)
    report = session_report(db, context.turn.session)
    if report is None:
        raise NoSessionReportError
    return _report_response(report)


@router.post("/reports", status_code=201)
def save_agent_report(
    body: AgentReportSave,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentReportSaved:
    """Save the whole document as the session's own report ("Findings").

    One report per session, created by its first write and updated by every
    later one. The markdown is stored verbatim. Once the session has a
    report, ``updated_at`` must match its current value: a missing or stale
    token 409s with the current report instead of overwriting it.
    """
    report = save_session_report(
        db,
        context.access,
        context.turn.session,
        expected=body.updated_at,
        markdown=body.markdown,
    )
    logger.info(
        "Agent report saved",
        extra={"report_id": str(report.id), "created_by": context.user.username},
    )
    return AgentReportSaved(
        report_id=report.id, name=report.name, updated_at=report.updated_at
    )


@router.post("/reports/edit")
def edit_agent_report(
    body: AgentReportEdit,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentReportResponse:
    """Replace one unique snippet of the session's report, no token needed."""
    report = edit_session_report(
        db, context.access, context.turn.session, body.old_string, body.new_string
    )
    logger.info(
        "Agent report edited",
        extra={"report_id": str(report.id), "created_by": context.user.username},
    )
    return _report_response(report)
