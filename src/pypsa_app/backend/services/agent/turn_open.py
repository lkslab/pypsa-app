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


def open_questions(session: AgentSession) -> list[QuestionPart]:
    """The question cards waiting on the session's last reply, in order: the
    `question` parts of the active, completed reply to the last prompt."""
    reply = last_reply(session)
    if reply is None or reply.status != MessageStatus.COMPLETE:
        return []
    return [
        QuestionPart.model_validate(part)
        for part in (reply.parts or {}).get("parts", [])
        if isinstance(part, dict) and part.get("type") == "question"
    ]


def _answer_parts(
    session: AgentSession, answers: list[AnswerCreate], *, has_text: bool
) -> list[AnswerPart]:
    """The `answer` parts a message carries, each checked against the open
    cards: one per card at most, and a card left out is answered by the
    text, so a message without text must cover every card."""
    waiting = {q.id: q for q in open_questions(session)}
    parts: list[AnswerPart] = []
    for answer in answers:
        question = waiting.get(answer.question_id)
        if question is None or any(p.question_id == question.id for p in parts):
            raise NoOpenQuestionError
        parts.append(
            AnswerPart(
                type="answer",
                question_id=question.id,
                key=question.key,
                values=list(answer.values),
            )
        )
    answered = {p.question_id for p in parts}
    left = [q.key for q in waiting.values() if q.id not in answered]
    if parts and left and not has_text:
        raise NoOpenQuestionError(unanswered=left)
    return parts


def open_interactive_turn(
    db: Session,
    session: AgentSession,
    content: str,
    message_id: uuid.UUID,
    answers: list[AnswerCreate] | None = None,
) -> bool:
    """Validate and persist a chat message, ``start_turn``'s open step, always opening.

    ``answers`` are the user's replies to the open question cards, stored as
    `answer` parts ahead of the text (which may be empty when they chose on
    every card). Refuses a disabled assistant, a session already mid-turn,
    an answer to a card that is not waiting, or a message that leaves a
    waiting card without an answer and carries no text for it.
    """
    _require_ready(db)
    parts: list[dict[str, object]] = []
    if answers:
        parts += [
            p.model_dump(mode="json")
            for p in _answer_parts(session, answers, has_text=bool(content.strip()))
        ]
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
    answers: list[AnswerCreate] | None = None,
) -> TurnStartedResponse:
    """Post a chat message, with the user's card answers if any, and queue its turn."""
    message_id = start_turn(
        partial(open_interactive_turn, db, session, content, answers=answers)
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
    "open_questions",
    "open_regenerate_turn",
    "open_spec",
    "start_interactive_turn",
    "start_regenerate_turn",
    "start_turn",
]
