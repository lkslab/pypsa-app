"""Agent session lifecycle outside the routes, so the project cascade can reuse it."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import DEFAULT_SESSION_NAME, AgentMessage, utcnow
from pypsa_app.backend.services.agent.capability import agent_capability
from pypsa_app.backend.services.agent.history import build_history

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, User

logger = logging.getLogger(__name__)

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
