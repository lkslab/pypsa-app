"""Model-proposed skill moves: opening the playground on a concept question,
and, after the user confirms, entering the study or leaving the playground."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.schemas.agent import (
    AgentSkillActivatedResponse,
    AgentSkillSet,
)
from pypsa_app.backend.services.agent.playground import PlaygroundSummary
from pypsa_app.backend.services.agent.session import transition_skill

router = APIRouter()


@router.post("/skill")
def set_skill(
    body: AgentSkillSet,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentSkillActivatedResponse:
    """Move the session to a skill (null for the main mode), validated
    against the transition table like the session route.

    The model opens the playground on its own reading of a concept question
    and makes every other move only after the user has confirmed, so a
    VIEWER's turn token is enough here, same as every other read the
    assistant does on the caller's behalf. The summary fields become the
    handover note when the playground closes. Entering the study returns
    the takeover note: the consultant's first turn starts as this one ends.
    """
    session = context.turn.session
    summary = PlaygroundSummary(
        concepts=tuple(body.concepts),
        toy_models=tuple(body.toy_models),
        suggested_topic=body.suggested_topic,
    )
    note = transition_skill(db, session, body.skill, summary=summary, in_turn=True)
    return AgentSkillActivatedResponse(active_skill=session.active_skill, note=note)
