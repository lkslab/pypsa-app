"""The shared turn-opening core, and the interactive chat opener built on it.

``open_spec`` is what every turn opener -- the interactive chat route and
the resume path -- funnels through. It inserts the new prompt/assistant message
pair, the assistant row QUEUED, and the `turn` job the worker claims it by. It
only flushes, never commits -- each caller owns its own commit, alongside
whatever else that opener's transaction needs. ``open_interactive_turn`` layers
the ordinary chat route's own pre-checks and first-message titling on top of it
and commits. ``start_turn`` runs either opener inline.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from sqlalchemy.exc import IntegrityError

from pypsa_app.backend import jobs
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import (
    DEFAULT_SESSION_NAME,
    AgentMessage,
    MessageStatus,
    utcnow,
)
from pypsa_app.backend.schemas.agent import TurnStartedResponse
from pypsa_app.backend.services.agent.errors import (
    NotLastReplyError,
    TurnInProgressError,
)
from pypsa_app.backend.services.agent.llm import agent_capability
from pypsa_app.backend.services.agent.session import derive_title
from pypsa_app.backend.services.agent.skills import invoke_skill
from pypsa_app.backend.services.agent.status import OPEN_STATUSES
from pypsa_app.backend.services.agent.versions import last_prompt, last_reply

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from agent_contract.skills import SkillName
    from pypsa_app.backend.models import AgentSession


class AssistantUnavailableError(DomainError):
    """Refused: no LLM provider is configured for the caller."""

    status_code = 409


def _require_ready(db: Session) -> None:
    if agent_capability(db).state != "ready":
        msg = (
            "The assistant is not configured. Ask an admin to enable one in "
            "Admin > Models."
        )
        raise AssistantUnavailableError(msg)


def _queue_reply(
    db: Session, session: AgentSession, prompt_id: uuid.UUID, message_id: uuid.UUID
) -> AgentMessage:
    """Add a QUEUED assistant row under ``message_id`` and its `turn` job."""
    reply = AgentMessage(
        id=message_id,
        session_id=session.id,
        prompt_id=prompt_id,
        role="assistant",
        parts={},
        status=MessageStatus.QUEUED,
    )
    db.add(reply)
    jobs.enqueue(db, "turn", message_id, group_key=f"session:{session.id}")
    return reply


def open_spec(
    db: Session,
    session: AgentSession,
    prompt_row: AgentMessage,
    *,
    message_id: uuid.UUID,
    skill: str | None = None,
) -> None:
    """Insert ``prompt_row`` and a fresh queued assistant row under
    ``message_id``, with the `turn` job the worker claims it by.

    Flushes only -- the caller commits, alongside whatever else its own
    transaction needs (an armed monitor, a titled session, a second message
    pair). A concurrent turn already open in this session hits the
    partial unique index on this flush, mapped here to ``TurnInProgressError``
    after a rollback. The caller never sees a raw ``IntegrityError``.

    A ``skill`` is invoked after the flush, so the session row locks after the
    message rows, as finalize does.

    ``prompt_row.id`` is assigned up front, so the input built from the
    committed row stamps any settled monitor it claims with that id as its
    ``delivered_message_id`` -- this turn's own prompt is what carries the
    outcome, there is no separate resume turn coming for it.
    """
    if prompt_row.id is None:
        prompt_row.id = uuid.uuid4()
    db.add(prompt_row)
    _queue_reply(db, session, prompt_row.id, message_id)
    _flush_pending(db, session, skill=skill)


def _flush_pending(
    db: Session, session: AgentSession, skill: str | None = None
) -> None:
    """Flush the pending rows, then invoke the turn's skill.

    The open-turn index trips here when a concurrent turn won the race.
    """
    session.updated_at = utcnow()
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise TurnInProgressError from exc
    if skill is not None:
        invoke_skill(db, session.id, skill)
        db.flush()  # the refresh below would discard the pending mark


def open_interactive_turn(
    db: Session,
    session: AgentSession,
    content: str,
    message_id: uuid.UUID,
    skill: str | None = None,
) -> bool:
    """The sync block of posting a chat message: validate and persist.
    ``start_turn``'s open step, always opening.

    Refuses a disabled assistant or a session already mid-turn. Titles a
    still-default-named session from its first message, then defers to
    ``open_spec`` for the shared insert-and-assemble core, and commits.
    """
    _require_ready(db)

    if not session.messages and session.name == DEFAULT_SESSION_NAME:
        session.name = derive_title(content) or DEFAULT_SESSION_NAME

    parts: list[dict[str, str]] = []
    if skill is not None:
        parts.append({"type": "skill", "name": skill})
    if content.strip() or skill is None:
        parts.append({"type": "text", "text": content})
    prompt_row = AgentMessage(
        session_id=session.id,
        role="user",
        parts={"version": 1, "parts": parts},
    )
    open_spec(db, session, prompt_row, message_id=message_id, skill=skill)
    db.commit()
    return True


def open_regenerate_turn(
    db: Session, session: AgentSession, target_id: uuid.UUID, message_id: uuid.UUID
) -> bool:
    """Deactivate the last reply and queue a new reply to its prompt."""
    _require_ready(db)
    if any(m.status in OPEN_STATUSES for m in session.messages):
        raise TurnInProgressError
    target = last_reply(session)
    if target is None or target.id != target_id or target.prompt_id is None:
        raise NotLastReplyError
    prompt_row = last_prompt(session)
    if prompt_row is None:
        raise NotLastReplyError

    # Flushed alone so the old row is inactive before the new one inserts.
    target.active = False
    db.flush()
    _queue_reply(db, session, prompt_row.id, message_id)
    _flush_pending(db, session)
    db.commit()
    return True


OpenFn = Callable[[uuid.UUID], bool]


def start_turn(open_fn: OpenFn) -> uuid.UUID | None:
    """Open a turn, the one way every turn starts.

    ``open_fn`` commits the queued row and its job, and reports whether it
    opened one; the worker claims the job and runs the turn. Returns the
    assistant message id, None when nothing opened.
    """
    message_id = uuid.uuid4()
    return message_id if open_fn(message_id) else None


def start_interactive_turn(
    db: Session, session: AgentSession, content: str, *, skill: SkillName | None
) -> TurnStartedResponse:
    """Post a chat message and queue its turn."""
    message_id = start_turn(
        partial(open_interactive_turn, db, session, content, skill=skill)
    )
    assert message_id is not None  # noqa: S101 - an interactive turn always opens
    return TurnStartedResponse(message_id=message_id)


def start_regenerate_turn(
    db: Session, session: AgentSession, message_id: uuid.UUID
) -> TurnStartedResponse:
    """Answer the session's last prompt again and queue the new reply's turn."""
    new_id = start_turn(partial(open_regenerate_turn, db, session, message_id))
    assert new_id is not None  # noqa: S101 - a regenerate always opens
    return TurnStartedResponse(message_id=new_id)


__all__ = [
    "AssistantUnavailableError",
    "TurnInProgressError",
    "open_interactive_turn",
    "open_regenerate_turn",
    "open_spec",
    "start_interactive_turn",
    "start_regenerate_turn",
    "start_turn",
]
