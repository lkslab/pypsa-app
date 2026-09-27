"""The consultant's first turn, opened the moment a turn that entered the study ends.

A turn that moves the session into the study (Bob's `activate_agent("study")`
on the user's yes, or the playground agent's) leaves one event row behind
through `session.transition_agent`: the study-opened note, or the playground's
handover note. Without this module the consultant would run only once the
user wrote again; here the finished turn's runner opens the next turn on that
row itself, the way a fired monitor's delivery does (`resume.py`), so the
consultant's first question follows the switch with no filler message.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from sqlalchemy import select

from agent.contract import STUDY_AGENT
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMessage, AgentSession
from pypsa_app.backend.services.agent.turn_open import TurnInProgressError, open_spec

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.agent.turn_spec import TurnSpec

logger = logging.getLogger(__name__)


def _text_of(message: AgentMessage) -> str:
    parts = message.parts.get("parts", []) if isinstance(message.parts, dict) else []
    return "".join(
        p.get("text", "")
        for p in parts
        if isinstance(p, dict) and p.get("type") == "text"
    )


def _handover_row(
    db: Session, session_id: uuid.UUID, finished_message_id: uuid.UUID
) -> AgentMessage | None:
    """The latest event row with text that landed after the finished turn's
    assistant row, the hand-off `transition_agent` wrote mid-turn."""
    finished = db.get(AgentMessage, finished_message_id)
    if finished is None:
        return None
    row = db.scalar(
        select(AgentMessage)
        .where(
            AgentMessage.session_id == session_id,
            AgentMessage.role == "event",
            AgentMessage.created_at > finished.created_at,
        )
        .order_by(AgentMessage.created_at.desc())
        .limit(1)
    )
    return row if row is not None and _text_of(row) else None


def prepare_study_turn(
    session_id: uuid.UUID,
    finished_message_id: uuid.UUID,
    finished_agent: str | None,
) -> TurnSpec | None:
    """Open the consultant's first turn after the turn that entered the study.

    Runs off the event loop once the finished turn's row is persisted.
    Opens nothing for a turn that already ran in the study (`finished_agent`),
    or unless the session is now in it and an event row landed after the
    finished turn's assistant row: a `/study` from the composer writes none,
    so it waits for the user's next message as before. Returns the committed
    turn's spec for `TurnRegistry.start`, or None, a concurrent turn included.
    """
    if finished_agent == STUDY_AGENT:
        return None
    with new_session() as db:
        session = db.get(AgentSession, session_id)
        if (
            session is None
            or session.active_agent != STUDY_AGENT
            or session.parent_message_id is not None
        ):
            return None
        handover = _handover_row(db, session_id, finished_message_id)
        if handover is None:
            return None
        try:
            spec = open_spec(db, session, handover, prompt=_text_of(handover))
        except TurnInProgressError:
            logger.warning(
                "A turn is already running, the study's first turn waits",
                extra={"session_id": str(session_id)},
                exc_info=True,
            )
            return None
        db.commit()
        return spec
