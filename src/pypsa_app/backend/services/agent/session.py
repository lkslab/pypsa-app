"""Agent session lifecycle outside the routes, so the project cascade can reuse it."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select, update
from sqlalchemy.orm import joinedload

from agent.study_types import PLAYGROUND as PLAYGROUND_TILE
from agent.study_types import is_known_study_type
from agent_contract.skills import PLAYGROUND_SKILL
from pypsa_app.backend.errors import DomainError, NotFoundError
from pypsa_app.backend.filters import (
    FieldMap,
    FieldSpec,
    apply_filter_to_query,
    project_coercer,
)
from pypsa_app.backend.kernel.workdir import create_session_dir
from pypsa_app.backend.models import (
    DEFAULT_SESSION_NAME,
    AgentMessage,
    AgentSession,
    MessageStatus,
    Project,
    TitleSource,
    utcnow,
)
from pypsa_app.backend.pagination import apply_pagination, list_meta
from pypsa_app.backend.schemas.agent import (
    AgentSessionAdminResponse,
    AgentSessionListResponse,
)
from pypsa_app.backend.services.agent.artifacts import ensure_specs
from pypsa_app.backend.services.agent.capability import agent_capability
from pypsa_app.backend.services.agent.versions import active_messages

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import User
    from pypsa_app.backend.pagination import FilteredListParams
    from pypsa_app.backend.schemas.agent import AgentSessionCreate, AgentSessionUpdate
    from pypsa_app.backend.services.agent.turns import TurnRegistry

logger = logging.getLogger(__name__)

_SESSION_FIELD_MAP: FieldMap = {}

TITLE_MAX_LENGTH = 80


class ToolCallNotFoundError(DomainError):
    """No stored turn of the session made a call with that id."""

    status_code = 404

    def __init__(self) -> None:
        super().__init__("Tool call not found")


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


def parts_text(parts: Any) -> str:
    """Concatenate the ``text`` fields of a message's text parts."""
    return "".join(
        part["text"] for part in parts.get("parts", []) if part.get("type") == "text"
    )


# A titling candidate has exactly a user message and its assistant reply.
_FIRST_EXCHANGE_MESSAGE_COUNT = 2


def _titling_guard_text(session: AgentSession) -> str | None:
    """The session's first user text while its title is still DERIVED, else None."""
    first_user = next((m for m in active_messages(session) if m.role == "user"), None)
    if first_user is None:
        return None
    user_text = parts_text(first_user.parts)
    return user_text if session.title_source == TitleSource.DERIVED else None


def first_exchange(db: Session, session_id: uuid.UUID) -> FirstExchange | None:
    """The opening user/assistant pair, if ``session_id`` is still eligible
    for auto-titling.

    Eligible means the session exists, has exactly
    one user message followed by one completed assistant message with
    non-empty text, and its ``title_source`` is still DERIVED. Event rows
    are not counted: an agent hand-off appends one mid-turn, and the
    exchange it follows is still the opening one.
    """
    session = db.get(AgentSession, session_id)
    if session is None:
        return None
    messages = [m for m in active_messages(session) if m.role != "event"]
    if (
        len(messages) != _FIRST_EXCHANGE_MESSAGE_COUNT
        or messages[0].role != "user"
        or messages[1].role != "assistant"
    ):
        return None
    assistant_message = messages[1]
    if assistant_message.status != MessageStatus.COMPLETE:
        return None
    assistant_text = parts_text(assistant_message.parts)
    if not assistant_text:
        return None
    user_text = _titling_guard_text(session)
    if user_text is None:
        return None
    return FirstExchange(user_text=user_text, assistant_text=assistant_text)


def apply_generated_title(db: Session, session_id: uuid.UUID, title: str) -> str | None:
    """Write a model-generated title, guarded by a fresh read of the session's
    ``title_source`` so a user rename during the model call wins.

    Returns the applied (derived) title on a successful write, or ``None``
    without writing when the session is gone, the session is user-named, or
    the derived title is empty.
    """
    session = db.get(AgentSession, session_id)
    if session is None or session.title_source == TitleSource.USER:
        return None
    new_title = derive_title(title)
    if not new_title:
        return None
    # Uses a Core update instead of `session.name = new_title`. Naming
    # updated_at's prior value explicitly in the SET clause suppresses the
    # column's own `onupdate`, so the write bumps nothing else on the row.
    # The WHERE re-checks title_source so a rename committed after the read wins.
    result = db.execute(
        update(AgentSession)
        .where(
            AgentSession.id == session_id,
            AgentSession.title_source != TitleSource.USER,
        )
        .values(
            name=new_title,
            title_source=TitleSource.GENERATED,
            title_set_at=utcnow(),
            updated_at=session.updated_at,
        )
    )
    if cast("CursorResult[Any]", result).rowcount != 1:
        db.rollback()
        return None
    db.commit()
    return new_title


def validate_study_type(study_type: str | None) -> str | None:
    """The tile a new session is opened from: null passes through, anything
    else must be a registered tile id (`agent.study_types`)."""
    if study_type is not None and not is_known_study_type(study_type):
        msg = f"Unknown study type: {study_type!r}"
        raise UnknownStudyTypeError(msg)
    return study_type


def cancel_session_turns(session: AgentSession, turns: TurnRegistry) -> bool:
    """Cancel ``session``'s own still-streaming turn.

    Collects every result before reducing with ``any``, so no message's turn
    is skipped because an earlier one already cancelled.
    """
    results = [
        turns.cancel(message.id)
        for message in session.messages
        if message.status == MessageStatus.STREAMING
    ]
    return any(results)


def delete_agent_session(
    session: AgentSession, db: Session, turns: TurnRegistry | None = None
) -> None:
    """Delete a session. The project directory is untouched.

    When ``turns`` is given, cancels the session's own still-streaming turn
    first, so nothing keeps running once its session row is gone. ORM
    cascades take care of its messages and monitors.
    """
    if turns is not None:
        cancel_session_turns(session, turns)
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
            AgentMessage.status == MessageStatus.STREAMING,
        )
    ).all()
    return dict(cast("Sequence[tuple[uuid.UUID, uuid.UUID]]", rows))


def get_own_session(db: Session, user: User, session_id: uuid.UUID) -> AgentSession:
    """The session, 404 unless the caller created it.

    Private even to an admin, who goes through ``get_session_for_admin``.
    """
    session = db.get(AgentSession, session_id)
    if session is None or session.user_id != user.id:
        msg = "Session not found"
        raise NotFoundError(msg)
    return session


def get_session_for_admin(db: Session, session_id: uuid.UUID) -> AgentSession:
    """Any session with its project's members eager-loaded, or a 404."""
    session = db.scalars(
        select(AgentSession)
        .options(joinedload(AgentSession.project).selectinload(Project.members))
        .where(AgentSession.id == session_id)
    ).first()
    if session is None:
        msg = "Session not found"
        raise NotFoundError(msg)
    return session


def list_own_sessions(
    db: Session, user: User, filter_q: str | None
) -> list[AgentSession]:
    """The caller's own sessions, newest activity first, optionally filtered."""
    query = apply_filter_to_query(
        select(AgentSession).where(AgentSession.user_id == user.id),
        filter_q,
        {"project": FieldSpec(AgentSession.project_id, project_coercer)},
    )
    return list(db.scalars(query.order_by(AgentSession.updated_at.desc())))


def get_session_message(
    db: Session, session: AgentSession, message_id: uuid.UUID
) -> AgentMessage:
    """One of the session's assistant messages, 404 for anything else."""
    row = db.get(AgentMessage, message_id)
    if row is None or row.session_id != session.id or row.role != "assistant":
        msg = "Message not found"
        raise NotFoundError(msg)
    return row


def validated_model(db: Session, model: str | None) -> str | None:
    """``model`` unchanged when it is unset or on the allowed list, else 422."""
    if model is not None and model not in agent_capability(db).models:
        msg = "Model is not in the allowed list"
        raise DomainError(msg, status_code=422)
    return model


def create_session(
    db: Session,
    user: User,
    project: Project,
    body: AgentSessionCreate,
    report_id: uuid.UUID | None,
) -> AgentSession:
    """Persist a new session in ``project``, create its session dir and
    scaffold its specs.yaml."""
    study_type = validate_study_type(body.study_type)
    session = AgentSession(
        user_id=user.id,
        name=body.name,
        title_source=(
            TitleSource.DERIVED
            if body.name == DEFAULT_SESSION_NAME
            else TitleSource.USER
        ),
        model=validated_model(db, body.model),
        project_id=project.id,
        instructions=body.instructions or None,
        study_type=study_type,
        # The playground tile puts its skill in effect from the first turn.
        skills=[PLAYGROUND_SKILL] if study_type == PLAYGROUND_TILE else [],
        report_id=report_id,
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    create_session_dir(project, session.id)
    ensure_specs(session)
    return session


def update_session(
    db: Session, session: AgentSession, body: AgentSessionUpdate
) -> AgentSession:
    """Apply a patch. Only the fields the body actually carries are touched."""
    if "name" in body.model_fields_set and body.name is not None:
        session.name = body.name
        session.title_source = TitleSource.USER
    # Null resets the model to the default, an omitted field must survive.
    if "model" in body.model_fields_set:
        session.model = validated_model(db, body.model)
    if "instructions" in body.model_fields_set:
        session.instructions = body.instructions or None
    db.commit()
    db.refresh(session)
    return session
