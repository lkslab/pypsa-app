"""The turn's own project access, resolved from its user rather than a request."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from pypsa_app.backend.audit import admin_override
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import AgentSession, Project, User
from pypsa_app.backend.policy import Access, effective_role
from pypsa_app.backend.services.accounts.auth import require_active
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Iterator
    from uuid import UUID

    from sqlalchemy.orm import Session


type TurnSession = AgentSession
"""The session row a turn's tools act on, named for the agent layer's annotations."""


def resolve_turn_access(
    db: Session, user_id: UUID, project_id: UUID, *, action: str, write: bool = True
) -> Access:
    """The ``Access`` ``user_id`` holds on ``project_id`` right now.

    Raises ``NotFoundError`` when there is no role at all: a removed member or a
    missing row, and ``AccountDisabledError`` for a user disabled since. An admin
    acting purely through the admin capability is audited as ``action`` when
    ``write`` is set.
    """
    user = db.get(User, user_id)
    project = db.scalars(
        select(Project)
        .options(selectinload(Project.members))
        .where(Project.id == project_id)
    ).first()
    if user is None or project is None:
        msg = "Project not found"
        raise NotFoundError(msg)
    require_active(user)
    access = effective_role(
        user,
        project,
        instance_visible_enabled=settings.sharing_instance_visible_enabled,
    )
    if access.role is None:
        msg = "Project not found"
        raise NotFoundError(msg)
    if access.via_admin and write:
        admin_override(user, project, action)
    return access


@contextmanager
def turn_scope(
    user_id: UUID, project_id: UUID, *, action: str, write: bool = True
) -> Iterator[tuple[Session, Access]]:
    """A fresh session and the turn user's ``Access`` resolved on it right now.

    The one door the agent opens a session through, so each of its calls
    re-checks the user (disabled or removed mid-turn is refused).
    """
    with new_session() as db:
        yield (
            db,
            resolve_turn_access(db, user_id, project_id, action=action, write=write),
        )


def load_turn_session(db: Session, session_id: UUID) -> AgentSession:
    """The turn's agent session row, a 404 once it is deleted."""
    session = db.get(AgentSession, session_id)
    if session is None:
        msg = "Session not found"
        raise NotFoundError(msg)
    return session
