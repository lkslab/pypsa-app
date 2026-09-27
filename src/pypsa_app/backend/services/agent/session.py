"""Agent session lifecycle outside the routes, so the project cascade can reuse it."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select, update

from agent.contract import (
    PLAYGROUND_SKILL,
    STUDY_SKILL,
    is_known_skill,
    is_known_study_type,
    is_transition,
)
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
from pypsa_app.backend.services.agent.playground import (
    PlaygroundSummary,
    chosen_topic,
    handover_note,
    topic_hint,
)

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.pagination import FilteredListParams
    from pypsa_app.backend.services.agent.turns import TurnRegistry

logger = logging.getLogger(__name__)

_SESSION_FIELD_MAP: FieldMap = {}

# Guards the tree walk against a stray cycle in the data, well past any
# real subagent nesting (a separate, model-facing cap lives on the dispatch
# side).
_MAX_DESCENDANT_DEPTH = 20

TITLE_MAX_LENGTH = 80


class ToolCallNotFoundError(DomainError):
    """No stored turn of the session made a call with that id."""

    status_code = 404

    def __init__(self) -> None:
        super().__init__("Tool call not found")


class UnknownSkillError(DomainError):
    """Refused: activation named a skill the app does not know."""

    status_code = 422


class SkillTransitionError(DomainError):
    """Refused: the skill transition table has no such move from the session's
    current skill (the study, for one, is left only by the app's handover)."""

    status_code = 409


class UnknownStudyTypeError(DomainError):
    """Refused: session creation named a study type the app does not know."""

    status_code = 422


def derive_title(content: str) -> str:
    """A one-line session title from the first message."""
    title = " ".join(content.split())
    if len(title) > TITLE_MAX_LENGTH:
        title = title[: TITLE_MAX_LENGTH - 1] + "…"
    return title


@dataclass(frozen=True)
class FirstExchange:
    """A titling candidate's opening user message and the assistant's reply."""

    user_text: str
    assistant_text: str


def _parts_text(parts: Any) -> str:
    """Concatenate the ``text`` fields of a message's text parts."""
    return "".join(
        part["text"] for part in parts.get("parts", []) if part.get("type") == "text"
    )


# A titling candidate has exactly a user message and its assistant reply.
_FIRST_EXCHANGE_MESSAGE_COUNT = 2


def _titling_guard_text(session: AgentSession) -> str | None:
    """The session's first user text, if the current name still matches the
    app-set default or the truncated title derived from it, else ``None``.
    """
    first_user = next((m for m in session.messages if m.role == "user"), None)
    if first_user is None:
        return None
    user_text = _parts_text(first_user.parts)
    if session.name == DEFAULT_SESSION_NAME or session.name == derive_title(user_text):
        return user_text
    return None


def first_exchange(db: Session, session_id: uuid.UUID) -> FirstExchange | None:
    """The opening user/assistant pair, if ``session_id`` is still eligible
    for auto-titling.

    Eligible means the session exists, is not a subagent child, has exactly
    one user message followed by one completed assistant message with
    non-empty text, and its name is still the app-set default or the
    truncated title `derive_title` derived from that user message. Event
    rows are not counted: a skill hand-off appends one mid-turn, and the
    exchange it follows is still the opening one.
    """
    session = db.get(AgentSession, session_id)
    if session is None or session.parent_message_id is not None:
        return None
    messages = [m for m in session.messages if m.role != "event"]
    if (
        len(messages) != _FIRST_EXCHANGE_MESSAGE_COUNT
        or messages[0].role != "user"
        or messages[1].role != "assistant"
    ):
        return None
    assistant_message = messages[1]
    if assistant_message.status != "complete":
        return None
    assistant_text = _parts_text(assistant_message.parts)
    if not assistant_text:
        return None
    user_text = _titling_guard_text(session)
    if user_text is None:
        return None
    return FirstExchange(user_text=user_text, assistant_text=assistant_text)


def apply_generated_title(db: Session, session_id: uuid.UUID, title: str) -> str | None:
    """Write a model-generated title, guarded by a fresh read of the session's
    current name so a user rename during the model call wins.

    Returns the applied (derived) title on a successful write, or ``None``
    without writing when the session is gone, the guard no longer matches, or
    the derived title is empty.
    """
    session = db.get(AgentSession, session_id)
    if session is None or _titling_guard_text(session) is None:
        return None
    new_title = derive_title(title)
    if not new_title:
        return None
    # Uses a Core update instead of `session.name = new_title`. Naming
    # updated_at's prior value explicitly in the SET clause suppresses the
    # column's own `onupdate`, so the write bumps nothing else on the row.
    db.execute(
        update(AgentSession)
        .where(AgentSession.id == session_id)
        .values(name=new_title, updated_at=session.updated_at)
    )
    db.commit()
    return new_title


def validate_study_type(study_type: str | None) -> str | None:
    """The tile a new session is opened from: null passes through, anything
    else must be a registered tile id (`agent.study_types`)."""
    if study_type is not None and not is_known_study_type(study_type):
        msg = f"Unknown study type: {study_type!r}"
        raise UnknownStudyTypeError(msg)
    return study_type


# What the agent that opened the study reads back from `activate_skill`: the
# consultant's first turn follows its reply at once (`services/agent/study_start.py`).
STUDY_TAKEOVER_NOTE = (
    "The consultant takes over as soon as this reply ends: close with one line "
    "saying the study starts, and ask nothing."
)


def study_opened_note(suggested_topic: str | None) -> str:
    """The event a study opened from the chat leaves for the consultant.

    The first line is what the chat shows; the second is the consultant's
    context, read as history but never rendered.
    """
    note = "Study started.\nOpened from the chat: continue from the conversation above."
    topic = chosen_topic(suggested_topic)
    return f"{note} {topic_hint(topic)}" if topic else note


def transition_skill(
    db: Session,
    session: AgentSession,
    target: str | None,
    *,
    summary: PlaygroundSummary | None = None,
    in_turn: bool = False,
) -> str | None:
    """Move the session to `target` (None for the main mode) for the turns
    that follow, if the skill transition table allows it. Returns what the
    calling agent reads back: `STUDY_TAKEOVER_NOTE` when the move entered
    the study, else None.

    Shared by the deterministic session route (the composer's slash
    commands) and the model-proposed back channel, so both refuse an unknown
    skill (`UnknownSkillError`, 422) and an illegal move
    (`SkillTransitionError`, 409) through the same identities. Staying put
    is an idempotent no-op. Leaving the playground appends one event
    message with the handover note (`services/agent/playground.py`) so the
    next turn's agent reads what was covered as history; so does a study
    the model opens from the main mode mid-turn (`in_turn`), with
    `study_opened_note`. Either row is what the consultant's first turn,
    opened right after the calling turn ends, runs on. The study is never
    left here: only the handover service ends it.
    """
    if target is not None and not is_known_skill(target):
        msg = f"Unknown skill: {target!r}"
        raise UnknownSkillError(msg)
    current = session.active_skill
    if not is_transition(current, target):
        msg = (
            f"Cannot move this session from {current or 'the main mode'} "
            f"to {target or 'the main mode'}"
        )
        raise SkillTransitionError(msg)
    if target == current:
        return None
    note: str | None = None
    if current == PLAYGROUND_SKILL:
        note = handover_note(session, target, summary)
    elif in_turn and target == STUDY_SKILL:
        note = study_opened_note(summary.suggested_topic if summary else None)
    if note is not None:
        db.add(
            AgentMessage(
                session_id=session.id,
                role="event",
                parts={"version": 1, "parts": [{"type": "text", "text": note}]},
            )
        )
    session.active_skill = target
    session.updated_at = utcnow()
    db.commit()
    return STUDY_TAKEOVER_NOTE if target == STUDY_SKILL else None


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

    Recurses one generation at a time, bounded by ``_MAX_DESCENDANT_DEPTH``
    against a stray cycle in the data.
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
    row is gone. The parent's own live turn is the one that dispatched the
    children and could dispatch more, so it needs the same treatment. Deletes
    the tree depth-first, leaves before their own parents, then the session
    itself. ORM cascades take care of each session's own messages and
    monitors.
    """
    descendants = descendant_sessions(db, session)
    if turns is not None:
        _cancel_streaming_turns(turns, [session, *descendants])
    for child in reversed(descendants):
        db.delete(child)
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


def live_message_ids(
    db: Session, session_ids: list[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID]:
    """Each of ``session_ids`` currently streaming assistant message id, for
    the session response's ``live_message_id``.

    The partial unique index on ``agent_messages`` guarantees at most one
    streaming row per session, so the mapping is unambiguous; a session with
    no streaming row is simply absent from the result.
    """
    if not session_ids:
        return {}
    rows = db.execute(
        select(AgentMessage.session_id, AgentMessage.id).where(
            AgentMessage.session_id.in_(session_ids),
            AgentMessage.status == "streaming",
        )
    ).all()
    return dict(cast("Sequence[tuple[uuid.UUID, uuid.UUID]]", rows))
