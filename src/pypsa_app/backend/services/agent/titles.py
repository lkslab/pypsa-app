"""The chat record's titling: the plan a turn carries, the derived and
generated titles and their guards."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import update

from pypsa_app.backend.models import (
    AgentSession,
    MessageStatus,
    Project,
    TitleSource,
    utcnow,
)
from pypsa_app.backend.schemas.turn import TitlePlan
from pypsa_app.backend.schemas.turn_events import TitleEvent
from pypsa_app.backend.services.agent.versions import active_messages
from pypsa_app.backend.services.projects.project import apply_generated_project_name

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.agent.turn_sink import TitleProposed

TITLE_MAX_LENGTH = 80


def derive_title(content: str) -> str:
    """A one-line session title from the first message."""
    title = " ".join(content.split())
    if len(title) > TITLE_MAX_LENGTH:
        title = title[: TITLE_MAX_LENGTH - 1] + "…"
    return title


def parts_text(parts: Any) -> str:
    """Concatenate the ``text`` fields of a message's text parts."""
    return "".join(
        part["text"] for part in parts.get("parts", []) if part.get("type") == "text"
    )


def titling_guard_text(session: AgentSession) -> str | None:
    """The session's first user text while its title is still DERIVED, else None."""
    first_user = next((m for m in active_messages(session) if m.role == "user"), None)
    if first_user is None:
        return None
    user_text = parts_text(first_user.parts)
    return user_text if session.title_source == TitleSource.DERIVED else None


def apply_generated_title(
    db: Session, session_id: uuid.UUID, title: str, *, commit: bool = True
) -> str | None:
    """Write a model-generated title, guarded by a fresh read of the session's
    ``title_source`` so a user rename during the model call wins.

    Returns the applied (derived) title on a successful write, or ``None``
    without writing when the session is gone, the session is user-named, or
    the derived title is empty. With ``commit=False`` the caller owns the
    transaction, and a refused write is not made, so nothing is rolled back.
    """
    session = db.get(AgentSession, session_id)
    if session is None or session.title_source == TitleSource.USER:
        return None
    new_title = derive_title(title)
    if not new_title:
        return None
    # Uses a Core update instead of `session.name = new_title`. Naming
    # updated_at's prior value explicitly in the SET clause suppresses the
    # column's own `onupdate`, so the write bumps nothing else on the row.
    # The WHERE re-checks title_source so a rename committed after the read wins.
    result = db.execute(
        update(AgentSession)
        .where(
            AgentSession.id == session_id,
            AgentSession.title_source != TitleSource.USER,
        )
        .values(
            name=new_title,
            title_source=TitleSource.GENERATED,
            title_set_at=utcnow(),
            updated_at=session.updated_at,
        )
    )
    if cast("CursorResult[Any]", result).rowcount != 1:
        if commit:
            db.rollback()
        return None
    if commit:
        db.commit()
    return new_title


# A first exchange is exactly the prompt and this turn's reply.
_FIRST_EXCHANGE_MESSAGES = 2


def _first_plan(db: Session, session: AgentSession) -> TitlePlan | None:
    messages = active_messages(session)
    if (
        len(messages) != _FIRST_EXCHANGE_MESSAGES
        or messages[0].role != "user"
        or messages[1].role != "assistant"
        or messages[1].status != MessageStatus.STREAMING
    ):
        return None
    user_text = titling_guard_text(session)
    if not user_text:
        return None
    project = db.get(Project, session.project_id)
    return TitlePlan(
        kind="first",
        user_text=user_text,
        name_project=project is not None and project.name_is_default,
    )


def title_plan(db: Session, session: AgentSession) -> TitlePlan | None:
    """The first title the agent should propose after this turn, or ``None``."""
    if session.title_source == TitleSource.DERIVED:
        return _first_plan(db, session)
    return None


def apply_title(
    db: Session, session_id: uuid.UUID, proposed: TitleProposed
) -> TitleEvent | None:
    """Write the proposed names through their guards, inside the caller's
    transaction. The event to log, or None when neither write landed."""
    session = db.get(AgentSession, session_id)
    assert session is not None  # noqa: S101 - the locked row's FK
    applied_session = (
        apply_generated_title(db, session_id, proposed.session_title, commit=False)
        if proposed.session_title is not None
        else None
    )
    applied_project = (
        apply_generated_project_name(
            db, session.project_id, proposed.project_name, commit=False
        )
        if proposed.project_name is not None
        else None
    )
    if applied_session is None and applied_project is None:
        return None
    return TitleEvent(
        session_title=applied_session,
        project_name=applied_project,
        project_id=session.project_id,
    )
