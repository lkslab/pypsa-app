"""The turn's own project access, resolved from its user rather than a request."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import AgentSession, User
from pypsa_app.backend.services.access.resolve import (
    load_project_for_access,
    resolve_access,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access


type TurnSession = AgentSession
"""The session row a turn's tools act on, named for the agent layer's annotations."""


@contextmanager
def turn_scope(
    user_id: UUID, project_id: UUID, *, action: str, write: bool = True
) -> Iterator[tuple[Session, Access]]:
    """A fresh session and the turn user's ``Access`` resolved on it right now.

    The one door the agent opens a session through, so each of its calls
    re-checks the user (disabled, deleted or removed mid-turn is refused).
    """
    with new_session() as db:
        user = db.get(User, user_id)
        project = load_project_for_access(db, project_id)
        yield (
            db,
            resolve_access(
                user,
                project,
                not_found="Project not found",
                action=action,
                write=write,
            ),
        )


def load_turn_session(db: Session, session_id: UUID) -> AgentSession:
    """The turn's agent session row, a 404 once it is deleted."""
    session = db.get(AgentSession, session_id)
    if session is None:
        msg = "Session not found"
        raise NotFoundError(msg)
    return session
