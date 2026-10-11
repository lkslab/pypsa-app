"""Scoped-credential dependencies every agent back-channel route takes."""

from typing import TYPE_CHECKING, Annotated, NamedTuple, cast

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db, load_project, resolve_access
from pypsa_app.backend.auth.authenticate import resolve_current_user
from pypsa_app.backend.models import AgentMessage, Project, ProjectRole, User
from pypsa_app.backend.policy import Access, satisfies

if TYPE_CHECKING:
    from pypsa_app.backend.auth.credentials import ScopedCredential


class TurnContext(NamedTuple):
    user: User
    turn: AgentMessage
    project: Project
    access: Access


def get_turn_context(
    request: Request,
    db: Session = Depends(get_db),
) -> TurnContext:
    """Resolve the Bearer credential to its user, turn and project, else 401."""
    user = resolve_current_user(request, db)
    credential: ScopedCredential | None = getattr(request.state, "credential", None)
    if user is None or credential is None or credential.kind != "turn":
        raise HTTPException(401, "Invalid turn token")
    turn = db.get(AgentMessage, credential.job_id)
    if (
        turn is None
        or turn.session.user_id != user.id
        or turn.session.project_id != credential.project_id
    ):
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
    """403 unless the credential's project access satisfies EDITOR."""
    if not satisfies(context.access, ProjectRole.EDITOR):
        raise HTTPException(
            403, f"You need the {ProjectRole.EDITOR.value} role on this project."
        )
    return context
