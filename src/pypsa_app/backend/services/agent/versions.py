"""The active thread of a session and the versions of its last reply."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import IntegrityError

from pypsa_app.backend.models import AgentMessage, AgentSession, MessageStatus, utcnow
from pypsa_app.backend.services.agent.errors import (
    NotLastReplyError,
    TurnInProgressError,
    UnknownVersionError,
)
from pypsa_app.backend.services.agent.status import OPEN_STATUSES

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

PROMPT_ROLES = {"user", "event"}


def text_of(message: AgentMessage) -> str:
    """The message's text parts, joined."""
    return "".join(
        p.get("text", "")
        for p in (message.parts or {}).get("parts", [])
        if p.get("type") == "text"
    )


def listed(words: list[str]) -> str:
    """`a`, `a and b`, `a, b and c`."""
    if len(words) <= 1:
        return "".join(words)
    return f"{', '.join(words[:-1])} and {words[-1]}"


def answer_text(part: dict[str, Any], text: str) -> str:
    """How an `answer` part reads to the model, as the user's reply to the
    card's key: the chosen values, or the words they typed instead."""
    key = part.get("key") or "open"
    values = [str(v) for v in part.get("values") or []]
    if values:
        head = f"Answer to the {key} question: {', '.join(values)}"
        return f"{head}\n{text}" if text else head
    if text:
        return f"Answer to the {key} question, in their own words:\n{text}"
    return f"Answer to the {key} question: none given"


def answers_text(parts: list[dict[str, Any]], text: str) -> str:
    """How a message's `answer` parts read together: one line per card
    chosen on, then the text once, as the words for the cards left to it."""
    if len(parts) == 1:
        return answer_text(parts[0], text)
    chosen = [p for p in parts if p.get("values")]
    typed = [str(p.get("key") or "open") for p in parts if not p.get("values")]
    lines = [answer_text(p, "") for p in chosen]
    if typed:
        noun = "question" if len(typed) == 1 else "questions"
        head = f"The {listed(typed)} {noun}"
        lines.append(
            f"{head}, in their own words:\n{text}" if text else f"{head}: none given"
        )
    elif text:
        lines.append(text)
    return "\n".join(lines)


def prompt_text(message: AgentMessage) -> str:
    """A user row's prompt: the answers to question cards rendered for the
    model, else its text, else `/<skill>` for a bare invocation."""
    text = text_of(message)
    answers = [
        p for p in (message.parts or {}).get("parts", []) if p.get("type") == "answer"
    ]
    if answers:
        return answers_text(answers, text)
    if text:
        return text
    skill = next(
        (
            p.get("name")
            for p in (message.parts or {}).get("parts", [])
            if p.get("type") == "skill"
        ),
        None,
    )
    return f"/{skill}" if skill else ""


def active_messages(session: AgentSession) -> list[AgentMessage]:
    """The session's messages minus superseded reply versions, in order."""
    # `is not False`: a transient row has no `active` until it is flushed.
    return [m for m in session.messages if m.active is not False]


def last_prompt(session: AgentSession) -> AgentMessage | None:
    """The newest user or event row."""
    return next((m for m in reversed(session.messages) if m.role in PROMPT_ROLES), None)


def last_reply(session: AgentSession) -> AgentMessage | None:
    """The active assistant row answering the last prompt, if there is one."""
    prompt = last_prompt(session)
    if prompt is None:
        return None
    return next(
        (
            m
            for m in active_messages(session)
            if m.role == "assistant" and m.prompt_id == prompt.id
        ),
        None,
    )


def completed_versions(
    session: AgentSession, prompt_id: uuid.UUID
) -> list[AgentMessage]:
    """Every completed reply to ``prompt_id``, active or not, oldest first."""
    # `session.messages` is already ordered by `created_at`.
    return [
        m
        for m in session.messages
        if m.role == "assistant"
        and m.prompt_id == prompt_id
        and m.status == MessageStatus.COMPLETE
    ]


def version_fields(session: AgentSession) -> dict[uuid.UUID, tuple[int, int]]:
    """``{last reply id: (1-based index, count)}`` when that reply is complete
    and its prompt has two or more completed versions, else empty."""
    reply = last_reply(session)
    if reply is None or reply.prompt_id is None:
        return {}
    if reply.status != MessageStatus.COMPLETE:
        return {}
    versions = completed_versions(session, reply.prompt_id)
    if len(versions) < 2:  # noqa: PLR2004
        return {}
    index = next(i for i, m in enumerate(versions, 1) if m.id == reply.id)
    return {reply.id: (index, len(versions))}


def set_active_version(
    db: Session, session: AgentSession, message_id: uuid.UUID, index: int
) -> None:
    """Make the last reply's ``index``-th completed version the active one."""
    if any(m.status in OPEN_STATUSES for m in session.messages):
        raise TurnInProgressError
    current = last_reply(session)
    if current is None or current.id != message_id or current.prompt_id is None:
        raise NotLastReplyError
    versions = completed_versions(session, current.prompt_id)
    if not 1 <= index <= len(versions):
        raise UnknownVersionError
    target = versions[index - 1]
    if target.id != current.id:
        # Separate flushes: the one-active-reply index sees each statement.
        current.active = False
        try:
            db.flush()
            target.active = True
            session.updated_at = utcnow()
            db.commit()
        except IntegrityError as exc:
            # A concurrent regenerate or switch committed first.
            db.rollback()
            raise TurnInProgressError from exc
    else:
        db.commit()
