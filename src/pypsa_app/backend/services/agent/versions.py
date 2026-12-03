"""The active thread of a session and the versions of its last reply."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import IntegrityError

from pypsa_app.backend.errors import ConflictError, UnprocessableError
from pypsa_app.backend.models import (
    OPEN_STATUSES,
    AgentMessage,
    AgentSession,
    MessageStatus,
    ProjectRole,
    utcnow,
)
from pypsa_app.backend.services.access.policy import require

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access

PROMPT_ROLES = {"user", "event"}


def text_of(message: AgentMessage) -> str:
    """The message's text parts, joined."""
    return "".join(
        p.get("text", "")
        for p in (message.parts or {}).get("parts", [])
        if p.get("type") == "text"
    )


BLANK_TOPIC_PROMPT = "I picked a topic on the new-chat screen. Start the study on it."


def render_answers(parts: list[dict[str, Any]], text: str) -> str:
    """The answers as the lines the model reads, one per part in batch order,
    the composer text last as the user's own words.

    A part stored before `other` existed meant an empty `values` was answered
    by the text, so it still reads that way when there is text.
    """
    lines: list[str] = []
    for part in parts:
        key, values = part["key"], part["values"]
        if not values:
            legacy = "other" not in part and text.strip()
            state = "answered in the user's own words" if legacy else "unanswered"
            lines.append(f"The {key} question: {state}")
            continue
        picks = values[:-1] if part.get("other") else values
        if picks:
            lines.append(f"Answer to the {key} question: {', '.join(picks)}")
        if part.get("other"):
            lines.append(f"Answer to the {key} question (other): {values[-1]}")
    if text.strip():
        lines.append(f"In the user's own words: {text}")
    return "\n".join(lines)


def prompt_text(message: AgentMessage) -> str:
    """A user row's prompt, the answers rendered for a row that answers a batch,
    the topic prompt for a blank one."""
    text = text_of(message)
    answers = [
        p for p in (message.parts or {}).get("parts", []) if p.get("type") == "answer"
    ]
    if answers:
        return render_answers(answers, text)
    return text or BLANK_TOPIC_PROMPT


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
    db: Session,
    access: Access,
    session: AgentSession,
    message_id: uuid.UUID,
    index: int,
) -> list[uuid.UUID]:
    """Make the last reply's ``index``-th completed version the active one.

    Returns the ids whose ``active`` flipped, the old one then the new one,
    empty when the target was already active."""
    require(access, ProjectRole.EDITOR)
    if any(m.status in OPEN_STATUSES for m in session.messages):
        msg = "A turn is already running in this session"
        raise ConflictError(msg)
    current = last_reply(session)
    if current is None or current.id != message_id or current.prompt_id is None:
        msg = "Only the last reply can be regenerated or switched"
        raise ConflictError(msg)
    versions = completed_versions(session, current.prompt_id)
    if not 1 <= index <= len(versions):
        msg = "No such version of this reply"
        raise UnprocessableError(msg)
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
            msg = "A turn is already running in this session"
            raise ConflictError(msg) from exc
        return [current.id, target.id]
    db.commit()
    return []
