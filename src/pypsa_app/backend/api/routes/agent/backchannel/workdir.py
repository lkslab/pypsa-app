"""Agent workdir write guard lookup."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.backchannel_deps import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.schemas.agent import AgentLiveRunResponse
from pypsa_app.backend.services.agent import turn_actions

router = APIRouter()


@router.get("/workdir/live-run")
def get_workdir_live_run(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentLiveRunResponse:
    """The run blocking workdir writes on the session's project, if any."""
    return turn_actions.session_live_run(db, context.turn.session)
