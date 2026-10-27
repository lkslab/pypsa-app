"""The api's half of titling: which plan, if any, a turn's request carries.

The database alone decides whether this turn still names the session's first
exchange (``first``: the title is the derived one) or lands a drift check
(``drift``) every ``RETITLE_CADENCE`` answered turns after a generated title.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    MessageStatus,
    Project,
    TitleSource,
)
from pypsa_app.backend.schemas.turn import TitlePlan
from pypsa_app.backend.services.agent.session import parts_text, titling_guard_text

# Answered turns between checks.
RETITLE_CADENCE = 3
# Chars kept per message, and in total (well under Jev's 32k-token context).
STATE_MESSAGE_BUDGET = 1500
STATE_TOTAL_BUDGET = 24_000


def _first_plan(db: Session, session: AgentSession) -> TitlePlan | None:
    """A first title from the session's first user text, while its name is
    still the derived one. The plan is built while the reply row is QUEUED
    (`begin_turn`), so it never looks at the reply: the names come from the
    prompt alone, and a turn that named nothing (the model failed, or the
    turn was cut) leaves the title derived, so the next turn tries again."""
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
    """The titling the agent should do on this turn, or ``None``.

    Called before the turn's reply is written: a first plan names the session
    (and a default-named project) from the prompt at turn start, a drift check
    waits for the reply, the one answer the cadence adds.
    """
    if session.title_source == TitleSource.DERIVED:
        return _first_plan(db, session)
    if session.title_source == TitleSource.GENERATED:
        return _drift_plan(db, session)
    return None


__all__ = ["RETITLE_CADENCE", "title_plan"]
