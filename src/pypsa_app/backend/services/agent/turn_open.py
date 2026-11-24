"""The shared turn-opening core, and the interactive chat opener built on it.

``open_spec`` is what the chat route and the resume path both go through. It
inserts the prompt and QUEUED assistant rows and the `turn` job the worker claims
it by, flushing only. ``open_interactive_turn`` adds the chat route's pre-checks
and titling and commits.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import IntegrityError

from pypsa_app.backend import jobs
from pypsa_app.backend.errors import ConflictError, UnprocessableError
from pypsa_app.backend.models import (
    DEFAULT_SESSION_NAME,
    OPEN_STATUSES,
    AgentMessage,
    MessageStatus,
    ProjectRole,
    utcnow,
)
from pypsa_app.backend.schemas.agent import TurnStartedResponse
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.agent.asks import answer_parts, open_batch
from pypsa_app.backend.services.agent.skills import invoke_skill
from pypsa_app.backend.services.agent.titles import derive_title
from pypsa_app.backend.services.agent.versions import last_prompt, last_reply
from pypsa_app.backend.services.llm import agent_capability

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession
    from pypsa_app.backend.schemas.agent import MessageContext, SkillName
    from pypsa_app.backend.schemas.questions import QuestionAnswer
    from pypsa_app.backend.services.access.policy import Access


def _require_ready(db: Session) -> None:
    if agent_capability(db).state != "ready":
        msg = (
            "The assistant is not configured. Ask an admin to enable one in "
            "Admin > Models."
        )
        raise ConflictError(msg)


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

    Flushes only, the caller commits. A concurrent open turn trips the partial
    unique index and raises ``ConflictError`` after a rollback.

    A ``skill`` is invoked after the flush, so the session row locks after the
    message rows, as finalize does.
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
        msg = "A turn is already running in this session"
        raise ConflictError(msg) from exc
    if skill is not None:
        invoke_skill(db, session.id, skill)
        db.flush()


def open_interactive_turn(
    db: Session,
    session: AgentSession,
    content: str,
    message_id: uuid.UUID,
    skill: str | None = None,
    context: MessageContext | None = None,
    answers: list[QuestionAnswer] | None = None,
) -> bool:
    """Validate and persist a chat message, ``start_turn``'s open step, always opening.

    Refuses a disabled assistant or a session already mid-turn. While a batch of
    questions is open the message answers it, a plain text covering the whole batch.
    """
    _require_ready(db)
    answers = answers or []
    if answers and skill is not None:
        msg = "A skill cannot be invoked together with answers"
        raise UnprocessableError(msg)
    if answers and any(m.status in OPEN_STATUSES for m in session.messages):
        msg = "A turn is already running in this session"
        raise ConflictError(msg)
    batch = open_batch(session) if skill is None else None
    if answers and batch is None:
        msg = "There are no open questions to answer"
        raise UnprocessableError(msg)

    if not session.messages and session.name == DEFAULT_SESSION_NAME:
        session.name = derive_title(content) or DEFAULT_SESSION_NAME

    parts: list[dict[str, Any]] = []
    if skill is not None:
        parts.append({"type": "skill", "name": skill})
    if batch is not None:
        parts.extend(answer_parts(batch, answers, content))
    if content.strip() or (skill is None and batch is None):
        parts.append({"type": "text", "text": content})
    prompt_row = AgentMessage(
        session_id=session.id,
        role="user",
        parts={"version": 1, "parts": parts},
        context=context.model_dump() if context is not None else None,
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
        msg = "A turn is already running in this session"
        raise ConflictError(msg)
    target = last_reply(session)
    if target is None or target.id != target_id or target.prompt_id is None:
        msg = "Only the last reply can be regenerated or switched"
        raise ConflictError(msg)
    prompt_row = last_prompt(session)
    if prompt_row is None:
        msg = "Only the last reply can be regenerated or switched"
        raise ConflictError(msg)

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

    ``open_fn`` commits the queued row and its job and reports whether it opened one.
    Returns the assistant message id, None when nothing opened.
    """
    message_id = uuid.uuid4()
    return message_id if open_fn(message_id) else None


def start_interactive_turn(
    db: Session,
    access: Access,
    session: AgentSession,
    content: str,
    *,
    skill: SkillName | None,
    context: MessageContext | None = None,
    answers: list[QuestionAnswer] | None = None,
) -> TurnStartedResponse:
    """Post a chat message and queue its turn."""
    require(access, ProjectRole.EDITOR)
    message_id = start_turn(
        partial(
            open_interactive_turn,
            db,
            session,
            content,
            skill=skill,
            context=context,
            answers=answers,
        )
    )
    assert message_id is not None  # noqa: S101 - an interactive turn always opens
    return TurnStartedResponse(message_id=message_id)


def start_regenerate_turn(
    db: Session, access: Access, session: AgentSession, message_id: uuid.UUID
) -> TurnStartedResponse:
    """Answer the session's last prompt again and queue the new reply's turn."""
    require(access, ProjectRole.EDITOR)
    new_id = start_turn(partial(open_regenerate_turn, db, session, message_id))
    assert new_id is not None  # noqa: S101 - a regenerate always opens
    return TurnStartedResponse(message_id=new_id)


__all__ = [
    "open_interactive_turn",
    "open_regenerate_turn",
    "open_spec",
    "start_interactive_turn",
    "start_regenerate_turn",
    "start_turn",
]
