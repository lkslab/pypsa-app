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
from pypsa_app.backend.services.agent.monitors import monitor_context

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import User
    from pypsa_app.backend.pagination import FilteredListParams
    from pypsa_app.backend.services.agent.turns import TurnRegistry

logger = logging.getLogger(__name__)

_SESSION_FIELD_MAP: FieldMap = {}

TITLE_MAX_LENGTH = 80

# Well past any real subagent nesting (a separate, model-facing depth cap
# lives on the dispatch side). This only guards the tree walk itself against
# a stray cycle in the data.
_MAX_DESCENDANT_DEPTH = 20


class TurnInProgressError(DomainError):
    """Refused: another message in this session is still streaming."""

    status_code = 409


class AssistantUnavailableError(DomainError):
    """Refused: no LLM provider is configured for the caller."""

    status_code = 409


class UnknownSkillError(DomainError):
    """Refused: activation named a skill the app does not know."""

    status_code = 422


class SubagentSessionError(DomainError):
    """Refused: a subagent's own child session is read-only outside the
    resume path that carries its monitor's outcome back to the parent."""

    status_code = 409


@dataclass(frozen=True)
class OpenedTurn:
    """The new assistant message id and the history payload for `TurnRegistry.start`."""

    message_id: uuid.UUID
    history: list[dict[str, Any]]
    monitors: dict[str, Any]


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

    Refuses a subagent's own child session outright: the resume path that
    carries its monitor's outcome to the parent never goes through here, so a
    posted user message on one is never legitimate.
    """
    if session.subagent_name is not None:
        msg = "This session belongs to a subagent and is read-only."
        raise SubagentSessionError(msg)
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

    return OpenedTurn(
        message_id=assistant_message.id,
        history=build_history(session),
        monitors=monitor_context(db, session),
    )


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


def _direct_children(db: Session, session: AgentSession) -> list[AgentSession]:
    """The sessions spawned from one of ``session``'s own messages."""
    message_ids = [m.id for m in session.messages]
    if not message_ids:
        return []
    return list(
        db.scalars(
            select(AgentSession).where(AgentSession.parent_message_id.in_(message_ids))
        )
    )


def descendant_sessions(
    db: Session, session: AgentSession, *, _depth: int = 0
) -> list[AgentSession]:
    """Every child, grandchild, ... session spawned (transitively) from a
    message in ``session``, pre-order (a session always precedes its own
    descendants).

    Recurses one generation at a time; ``_MAX_DESCENDANT_DEPTH`` bounds it
    against a stray cycle in the data, well past any real subagent nesting.
    """
    if _depth >= _MAX_DESCENDANT_DEPTH:
        return []
    children = _direct_children(db, session)
    descendants = list(children)
    for child in children:
        descendants.extend(descendant_sessions(db, child, _depth=_depth + 1))
    return descendants


def _cancel_streaming_turns(turns: TurnRegistry, sessions: list[AgentSession]) -> bool:
    """Cancel every still-streaming message's turn across ``sessions``.

    Collects every result before reducing with ``any`` so a later session's
    turn is never skipped just because an earlier one already cancelled.
    """
    results = [
        turns.cancel(message.id)
        for s in sessions
        for message in s.messages
        if message.status == "streaming"
    ]
    return any(results)


def cancel_session_turns(
    db: Session, session: AgentSession, turns: TurnRegistry
) -> bool:
    """Cancel ``session``'s own streaming turn and every descendant's, so
    stopping a parent stops its children and grandchildren too.

    A cancelled child's monitor falls out of the reconcile tick's own
    ``cancelled`` decision on the next pass, no separate path needed here.
    """
    return _cancel_streaming_turns(turns, [session, *descendant_sessions(db, session)])


def delete_agent_session(
    session: AgentSession, db: Session, turns: TurnRegistry | None = None
) -> None:
    """Delete a session and its whole subagent tree. The project directory is
    untouched.

    When ``turns`` is given, cancels the session's own still-streaming turn
    and every descendant's first, so nothing keeps running once its session
    row is gone — the parent's own live turn is the one that dispatched the
    children and could dispatch more, so it needs the same treatment. Deletes
    the tree depth-first, leaves before their own parents, then the session
    itself; ORM cascades take care of each session's own messages and
    monitors.
    """
    descendants = descendant_sessions(db, session)
    if turns is not None:
        _cancel_streaming_turns(turns, [session, *descendants])
    for child in reversed(descendants):
        db.delete(child)
    db.delete(session)
    db.commit()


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
