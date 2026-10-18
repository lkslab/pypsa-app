"""Explicit monitor arming, for a run or task the model did not itself start."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.backchannel_deps import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.schemas.agent import AgentMonitorArm, MonitorResponse
from pypsa_app.backend.services.agent import turn_actions

router = APIRouter()


@router.post("/monitors")
def create_agent_monitor(
    body: AgentMonitorArm,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> MonitorResponse:
    """Arm a watch over a project run the session did not start, or a task
    the caller queued in an earlier turn. Either way the
    editor role is needed.
    """
    return turn_actions.arm_session_monitor(
        db,
        context.access,
        context.turn.session,
        subject_id=body.subject_id,
        timeout=body.timeout,
    )


__all__ = ["router"]
