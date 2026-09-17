"""Model-proposed skill activation, only after the user confirms in chat."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from agent.skills import is_known_skill
from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.schemas.agent import (
    AgentSkillActivatedResponse,
    SkillActivate,
)

router = APIRouter()


@router.post("/activate-skill")
def activate_skill(
    body: SkillActivate,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentSkillActivatedResponse:
    """Turn on a skill for the rest of the session, one-way and sticky.

    The model calls this only after the user has confirmed they want the
    guided flow, so a VIEWER's turn token is enough here, same as every
    other read the assistant does on the caller's behalf.
    """
    if not is_known_skill(body.skill):
        msg = f"Unknown skill: {body.skill!r}"
        raise DomainError(msg, status_code=422)
    context.turn.session.active_skill = body.skill
    db.commit()
    return AgentSkillActivatedResponse(active_skill=body.skill)
