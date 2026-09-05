"""Shared turn-token dependency for the agent back-channel routes."""

from typing import Annotated, NamedTuple

from fastapi import Depends, Header, HTTPException
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.models import AgentMessage, Project, User
from pypsa_app.backend.utils.agent_token import verify_turn_token


class TurnContext(NamedTuple):
    user: User
    turn: AgentMessage


def get_turn_context(
    authorization: Annotated[str, Header()],
    db: Session = Depends(get_db),
) -> TurnContext:
    """Resolve the Bearer turn token to its user and message. 401 on anything invalid.

    The turn's message must exist and belong to the token's user, since every
    route here works from the message's session.
    """
    token = authorization.removeprefix("Bearer ").strip()
    data = verify_turn_token(token)
    if data is None:
        raise HTTPException(401, "Invalid turn token")
    user = db.get(User, data.user_id)
    if user is None:
        raise HTTPException(401, "Invalid turn token")
    turn = db.get(AgentMessage, data.turn_id)
    if turn is None or turn.session.user_id != user.id:
        raise HTTPException(401, "Invalid turn token")
    return TurnContext(user, turn)


def session_project(db: Session, context: TurnContext) -> Project:
    """The session's project, or a 409 when it has none."""
    session = context.turn.session
    project = (
        db.get(Project, session.project_id) if session.project_id is not None else None
    )
    if project is None:
        raise HTTPException(409, "Session has no project")
    return project
