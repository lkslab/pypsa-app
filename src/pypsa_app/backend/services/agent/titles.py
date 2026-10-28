"""The chat record's titling: the plan a turn carries, the derived and
generated titles and their guards."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select, update

from pypsa_app.backend.models import (
    AgentMessage,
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


# Answered turns between checks.
RETITLE_CADENCE = 3
# Chars kept per message, and in total (well under a decision model's context).
STATE_MESSAGE_BUDGET = 1500
STATE_TOTAL_BUDGET = 24_000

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


def _drift_plan(db: Session, session: AgentSession) -> TitlePlan | None:
    """A drift check when this turn makes the answered count a positive
    multiple of the cadence. A window holding no user message (resumed turns
    only) is never due: nothing to name it from."""
    if session.title_set_at is None:
        return None
    messages = db.scalars(
        select(AgentMessage)
        .where(
            AgentMessage.session_id == session.id,
            AgentMessage.active.is_(True),
            AgentMessage.role.in_(("user", "assistant")),
            AgentMessage.created_at > session.title_set_at,
        )
        .order_by(AgentMessage.created_at)
    ).all()
    answered = 1 + sum(
        1
        for m in messages
        if m.role == "assistant" and m.status == MessageStatus.COMPLETE
    )
    if answered % RETITLE_CADENCE:
        return None

    header = f"Title: {session.name}"
    lines = [
        f"{m.role}: {text[:STATE_MESSAGE_BUDGET]}"
        for m in messages
        if (text := parts_text(m.parts))
    ]
    total = len(header) + sum(len(line) + 1 for line in lines)
    while lines and total > STATE_TOTAL_BUDGET:
        total -= len(lines.pop(0)) + 1
    user_text = next(
        (
            text
            for m in reversed(messages)
            if m.role == "user" and (text := parts_text(m.parts))
        ),
        "",
    )
    if not user_text:
        return None
    return TitlePlan(
        kind="drift", user_text=user_text, state="\n".join([header, *lines])
    )


def title_plan(db: Session, session: AgentSession) -> TitlePlan | None:
    """The titling the agent should do after this turn, or ``None``.

    Called while the turn's reply is still streaming: that reply is the one
    answer the drift cadence adds, and a first exchange is only the prompt and
    that reply.
    """
    if session.title_source == TitleSource.DERIVED:
        return _first_plan(db, session)
    if session.title_source == TitleSource.GENERATED:
        return _drift_plan(db, session)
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
