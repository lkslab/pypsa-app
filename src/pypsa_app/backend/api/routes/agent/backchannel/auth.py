"""Shared turn-token dependency for the agent back-channel routes."""

from typing import Annotated, NamedTuple, cast

from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, load_project, resolve_access
from pypsa_app.backend.models import AgentMessage, Project, ProjectRole, User
from pypsa_app.backend.policy import Access, satisfies
from pypsa_app.backend.utils.agent_token import verify_turn_token


class TurnContext(NamedTuple):
    user: User
    turn: AgentMessage
    project: Project
    access: Access


def get_turn_context(
    request: Request,
    authorization: Annotated[str, Header()],
    db: Session = Depends(get_db),
) -> TurnContext:
    """Resolve the Bearer turn token to its user, message and project. 401 on
    anything invalid at the token layer.

    The turn's message must exist and belong to the token's user, since every
    route here works from the message's session. From there the session's
    project (every session lives in one) is resolved through the same
    ``resolve_access`` ladder every project-scoped route uses: 404 when the
    caller holds no role on it (e.g. removed from the project since the token
    was minted), 403 when it ranks below VIEWER — vacuous today since VIEWER
    is the bottom rung, kept for parity with every other call site.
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

    project = load_project(db, turn.session.project_id)
    access = resolve_access(
        user,
        project,
        ProjectRole.VIEWER,
        not_found="Project not found",
        request=request,
    )
    return TurnContext(user, turn, cast("Project", project), access)


def require_editor(
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> TurnContext:
    """403 unless the turn token's project access satisfies EDITOR."""
    if not satisfies(context.access, ProjectRole.EDITOR):
        raise HTTPException(
            403, f"You need the {ProjectRole.EDITOR.value} role on this project."
        )
    return context
