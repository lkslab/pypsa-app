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
from pypsa_app.backend.schemas.agent import (
    AnswerCreate,
    AnswerPart,
    QuestionPart,
    TurnStartedResponse,
)
from pypsa_app.backend.services.agent.errors import (
    NoOpenQuestionError,
    NotLastReplyError,
    TurnInProgressError,
)
from pypsa_app.backend.services.agent.llm import agent_capability
from pypsa_app.backend.services.agent.session import derive_title
from pypsa_app.backend.services.agent.status import OPEN_STATUSES
from pypsa_app.backend.services.agent.versions import last_prompt, last_reply

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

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
) -> None:
    """Insert ``prompt_row`` and a fresh queued assistant row under
    ``message_id``, with the `turn` job the worker claims it by.

    Flushes only, the caller commits. A concurrent open turn trips the partial
    unique index and raises ``TurnInProgressError`` after a rollback.
    """
    if prompt_row.id is None:
        prompt_row.id = uuid.uuid4()
    db.add(prompt_row)
    _queue_reply(db, session, prompt_row.id, message_id)
    _flush_pending(db, session)


def _flush_pending(db: Session, session: AgentSession) -> None:
    """Flush the pending rows.

    The open-turn index trips here when a concurrent turn won the race.
    """
    session.updated_at = utcnow()
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise TurnInProgressError from exc


def open_question(session: AgentSession) -> QuestionPart | None:
    """The question card waiting on the session's last reply, if any: the
    `question` part of the active, completed reply to the last prompt."""
    reply = last_reply(session)
    if reply is None or reply.status != MessageStatus.COMPLETE:
        return None
    for part in (reply.parts or {}).get("parts", []):
        if isinstance(part, dict) and part.get("type") == "question":
            return QuestionPart.model_validate(part)
    return None


def _answer_part(session: AgentSession, answer: AnswerCreate) -> AnswerPart:
    """The `answer` part a message carries, checked against the open card."""
    question = open_question(session)
    if question is None or question.id != answer.question_id:
        raise NoOpenQuestionError
    return AnswerPart(
        type="answer",
        question_id=question.id,
        key=question.key,
        values=list(answer.values),
    )


def open_interactive_turn(
    db: Session,
    session: AgentSession,
    content: str,
    message_id: uuid.UUID,
    answer: AnswerCreate | None = None,
) -> bool:
    """Validate and persist a chat message, ``start_turn``'s open step, always opening.

    ``answer`` is the user's reply to the open question card, stored as an
    `answer` part ahead of the text (which may be empty when they chose on
    the card). Refuses a disabled assistant, a session already mid-turn, or
    an answer to a card that is not the one waiting.
    """
    _require_ready(db)
    parts: list[dict[str, object]] = []
    if answer is not None:
        parts.append(_answer_part(session, answer).model_dump(mode="json"))
    if content.strip():
        parts.append({"type": "text", "text": content})

    if not session.messages and session.name == DEFAULT_SESSION_NAME:
        session.name = derive_title(content) or DEFAULT_SESSION_NAME

    prompt_row = AgentMessage(
        session_id=session.id,
        role="user",
        parts={"version": 1, "parts": parts},
    )
    open_spec(db, session, prompt_row, message_id=message_id)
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

    ``open_fn`` commits the queued row and its job and reports whether it opened one.
    Returns the assistant message id, None when nothing opened.
    """
    message_id = uuid.uuid4()
    return message_id if open_fn(message_id) else None


def start_interactive_turn(
    db: Session,
    session: AgentSession,
    content: str,
    answer: AnswerCreate | None = None,
) -> TurnStartedResponse:
    """Post a chat message, with the user's card answer if any, and queue its turn."""
    message_id = start_turn(
        partial(open_interactive_turn, db, session, content, answer=answer)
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
    "NoOpenQuestionError",
    "TurnInProgressError",
    "open_interactive_turn",
    "open_question",
    "open_regenerate_turn",
    "open_spec",
    "start_interactive_turn",
    "start_regenerate_turn",
    "start_turn",
]
