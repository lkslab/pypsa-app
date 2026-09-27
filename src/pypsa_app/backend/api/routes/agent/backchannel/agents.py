"""Model-proposed agent activation, only after the user confirms in chat."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.schemas.agent import (
    AgentActivate,
    AgentActivatedResponse,
)
from pypsa_app.backend.services.agent.session import (
    activate_agent as activate_agent_service,
)

router = APIRouter()


@router.post("/activate-agent")
def activate_agent(
    body: AgentActivate,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentActivatedResponse:
    """Switch the session's primary agent for the rest of the session,
    one-way and sticky.

    The model calls this only after the user has confirmed they want the
    guided flow, so a VIEWER's turn token is enough here, same as every
    other read the assistant does on the caller's behalf.
    """
    activate_agent_service(db, context.turn.session, body.agent)
    return AgentActivatedResponse(active_agent=body.agent)
