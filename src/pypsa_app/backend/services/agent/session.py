"""Agent session lifecycle outside the routes, so the project cascade can reuse it."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from agent.skills import is_known_skill
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.filters import FieldMap, apply_filter_to_query
from pypsa_app.backend.models import (
    DEFAULT_SESSION_NAME,
    AgentMessage,
    AgentSession,
    utcnow,
)
from pypsa_app.backend.pagination import apply_pagination, list_meta
from pypsa_app.backend.schemas.agent import (
    AgentSessionAdminResponse,
    AgentSessionListResponse,
)
from pypsa_app.backend.services.agent.capability import agent_capability
from pypsa_app.backend.services.agent.history import build_history

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import User
    from pypsa_app.backend.pagination import FilteredListParams

logger = logging.getLogger(__name__)

_SESSION_FIELD_MAP: FieldMap = {}

TITLE_MAX_LENGTH = 80


class TurnInProgressError(DomainError):
    """Refused: another message in this session is still streaming."""

    status_code = 409


class AssistantUnavailableError(DomainError):
    """Refused: no LLM provider is configured for the caller."""

    status_code = 409


class ToolCallNotFoundError(DomainError):
    """No stored turn of the session made a call with that id."""

    status_code = 404

    def __init__(self) -> None:
        super().__init__("Tool call not found")


class UnknownSkillError(DomainError):
    """Refused: activation named a skill the app does not know."""

    status_code = 422


@dataclass(frozen=True)
class OpenedTurn:
    """The new assistant message id and the history payload for `TurnRegistry.start`."""

    message_id: uuid.UUID
    history: list[dict[str, Any]]


def derive_title(content: str) -> str:
    """A one-line session title from the first message."""
    title = " ".join(content.split())
    if len(title) > TITLE_MAX_LENGTH:
        title = title[: TITLE_MAX_LENGTH - 1] + "…"
    return title


def open_turn(
    db: Session, session: AgentSession, user: User, content: str
) -> OpenedTurn:
    """The sync block of posting a message: validate, persist, and hand back
    what `TurnRegistry.start` needs.

    Refuses a disabled assistant or a session already mid-turn. Titles a
    still-default-named session from its first message, adds the user and
    streaming assistant messages, commits, and returns the assistant message
    id with the history `TurnRegistry.start` sends onward.
    """
    if agent_capability(db, user.id).state != "ready":
        msg = "The assistant is not configured. Set an LLM provider in Settings."
        raise AssistantUnavailableError(msg)
    if any(m.status == "streaming" for m in session.messages):
        msg = "A turn is already running in this session"
        raise TurnInProgressError(msg)

    if not session.messages and session.name == DEFAULT_SESSION_NAME:
        session.name = derive_title(content) or DEFAULT_SESSION_NAME

    user_message = AgentMessage(
        session_id=session.id,
        role="user",
        parts={"version": 1, "parts": [{"type": "text", "text": content}]},
    )
    assistant_message = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status="streaming"
    )
    db.add_all([user_message, assistant_message])
    session.updated_at = utcnow()
    db.commit()
    db.refresh(session)

    return OpenedTurn(message_id=assistant_message.id, history=build_history(session))


def activate_skill(db: Session, session: AgentSession, skill: str) -> None:
    """Turn on a skill for the rest of the session, one-way and sticky.

    Shared by the deterministic session route (the composer's `/study`
    control) and the model-proposed back channel, so both refuse an unknown
    skill through the same `UnknownSkillError` identity. Re-activating the
    same skill is an idempotent no-op; this never clears one.
    """
    if not is_known_skill(skill):
        msg = f"Unknown skill: {skill!r}"
        raise UnknownSkillError(msg)
    session.active_skill = skill
    db.commit()


def delete_agent_session(session: AgentSession, db: Session) -> None:
    """Delete a session and its messages. The project directory is untouched."""
    db.delete(session)
    db.commit()


def find_tool_call(session: AgentSession, call_id: str) -> dict[str, Any]:
    """The stored tool-call part with that id, with the message it sits in.

    Parts are stored as the turn accumulated them, so this is the one place
    the whole `result` is read back out; the message list's schema drops it.
    A part stored without one (a turn before results were kept) falls back
    to the turn's recorded model history, which holds the outer agent's
    returns; a nested agent's own calls are not in it and stay bare.
    """
    for message in session.messages:
        parts = (message.parts or {}).get("parts") or []
        for part in parts:
            if part.get("type") == "tool-call" and part.get("id") == call_id:
                found = {**part, "message_id": message.id}
                if "result" not in found:
                    found["result"] = _recorded_return(message, call_id)
                return found
    raise ToolCallNotFoundError


def _recorded_return(message: AgentMessage, call_id: str) -> Any:
    """The content of the tool-return part with that call id in the turn's
    recorded model history, or None."""
    for recorded in message.model_messages or []:
        for part in recorded.get("parts") or []:
            if (
                part.get("part_kind") == "tool-return"
                and part.get("tool_call_id") == call_id
            ):
                return part.get("content")
    return None


def list_sessions_page(
    db: Session, filters: FilteredListParams
) -> AgentSessionListResponse:
    """List every assistant session (admin only), across every user and
    project, with the same text search sibling admin lists apply.

    No facet fields yet, filtering happens through the text search over name.
    """
    query = select(AgentSession)

    query = apply_filter_to_query(
        query, filters.filter_q, _SESSION_FIELD_MAP, text_fields=(AgentSession.name,)
    )

    sessions_query, total = apply_pagination(
        query,
        AgentSession,
        filters,
        session=db,
        allowed_sort_fields={"created_at", "updated_at", "name"},
    )
    sessions = db.scalars(sessions_query).all()
    return AgentSessionListResponse(
        data=[AgentSessionAdminResponse.model_validate(s) for s in sessions],
        meta=list_meta(total, filters, len(sessions)),
    )
