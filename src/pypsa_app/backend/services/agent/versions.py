"""The active thread of a session and the versions of its last reply."""

import uuid

from pypsa_app.backend.models import AgentMessage, AgentSession, MessageStatus

_PROMPT_ROLES = {"user", "event"}


def active_messages(session: AgentSession) -> list[AgentMessage]:
    """The session's messages minus superseded reply versions, in order."""
    # `is not False`: a transient row has no `active` until it is flushed.
    return [m for m in session.messages if m.active is not False]


def last_prompt(session: AgentSession) -> AgentMessage | None:
    """The newest user or event row."""
    return next(
        (m for m in reversed(session.messages) if m.role in _PROMPT_ROLES), None
    )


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
    return sorted(
        (
            m
            for m in session.messages
            if m.role == "assistant"
            and m.prompt_id == prompt_id
            and m.status == MessageStatus.COMPLETE
        ),
        key=lambda m: m.created_at,
    )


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
