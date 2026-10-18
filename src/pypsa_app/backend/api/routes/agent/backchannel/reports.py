"""Agent report read, edit and save, the assistant's own side of the report a
project editor may also have open."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.backchannel_deps import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.schemas.agent import (
    AgentReportEdit,
    AgentReportResponse,
    AgentReportSave,
    AgentReportSaved,
)
from pypsa_app.backend.services.agent import turn_actions

router = APIRouter()


@router.get("/reports")
def get_agent_report(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentReportResponse:
    """Read the session's bound report, markdown plus the ``updated_at``
    token a later ``POST`` must echo back."""
    return turn_actions.read_report_action(db, context.access, context.turn.session)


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
    return turn_actions.save_report_action(
        db,
        context.access,
        context.turn.session,
        expected=body.updated_at,
        markdown=body.markdown,
    )


@router.post("/reports/edit")
def edit_agent_report(
    body: AgentReportEdit,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentReportResponse:
    """Replace one unique snippet of the session's report, no token needed."""
    return turn_actions.edit_report_action(
        db, context.access, context.turn.session, body.old_string, body.new_string
    )
