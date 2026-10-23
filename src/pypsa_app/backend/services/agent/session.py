"""Agent session lifecycle outside the routes, so the project cascade can reuse it."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import delete, select, update
from sqlalchemy.orm import joinedload

from pypsa_app.backend import jobs
from pypsa_app.backend.audit import audit_admin_delete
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
    BoardChart,
    MessageStatus,
    Project,
    TitleSource,
    utcnow,
)
from pypsa_app.backend.pagination import apply_pagination, list_meta
from pypsa_app.backend.schemas.agent import (
    PLAYGROUND_SKILL,
    AgentCancelResponse,
    AgentSessionAdminResponse,
    AgentSessionListResponse,
)
from pypsa_app.backend.services.agent.artifacts import ensure_specs
from pypsa_app.backend.services.agent.llm import agent_capability
from pypsa_app.backend.services.agent.status import OPEN_STATUSES, settle_message
from pypsa_app.backend.services.agent.versions import active_messages

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import User
    from pypsa_app.backend.schemas.agent import AgentSessionCreate, AgentSessionUpdate
    from pypsa_app.backend.schemas.common import FilteredListParams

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


def parts_text(parts: Any) -> str:
    """Concatenate the ``text`` fields of a message's text parts."""
    return "".join(
        part["text"] for part in parts.get("parts", []) if part.get("type") == "text"
    )


def titling_guard_text(session: AgentSession) -> str | None:
    """The session's first user text while its title is still DERIVED, else None."""
    first_user = next((m for m in active_messages(session) if m.role == "user"), None)
    if first_user is None:
        return None
    user_text = parts_text(first_user.parts)
    return user_text if session.title_source == TitleSource.DERIVED else None


def apply_generated_title(
    db: Session, session_id: uuid.UUID, title: str, *, commit: bool = True
) -> str | None:
    """Write a model-generated title, guarded by a fresh read of the session's
    ``title_source`` so a user rename during the model call wins.

    Returns the applied (derived) title on a successful write, or ``None``
    without writing when the session is gone, the session is user-named, or
    the derived title is empty. With ``commit=False`` the caller owns the
    transaction, and a refused write is not made, so nothing is rolled back.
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
        if commit:
            db.rollback()
        return None
    if commit:
        db.commit()
    return new_title


def validate_study_type(study_type: str | None) -> str | None:
    """The tile a new session is opened from: null passes through, anything
    else must be a registered tile id (`agent.study_types`).

    Imported here: a server-mode api never loads the agent package at import.
    """
    from pypsa_app.backend.agent.study_types import (  # noqa: PLC0415
        is_known_study_type,
    )

    if study_type is not None and not is_known_study_type(study_type):
        msg = f"Unknown study type: {study_type!r}"
        raise UnknownStudyTypeError(msg)
    return study_type


def request_cancel(
    db: Session, session: AgentSession
) -> tuple[AgentCancelResponse, list[uuid.UUID]]:
    """Flag the cancel on ``session``'s open turn's job.

    A job no worker holds is settled CANCELLED here, a held one is left to its worker.
    Also returns the ids settled here, whose log streams the caller ends.
    """
    open_ids = db.scalars(
        select(AgentMessage.id).where(
            AgentMessage.session_id == session.id,
            AgentMessage.status.in_(OPEN_STATUSES),
        )
    ).all()
    cancelled = False
    settled: list[uuid.UUID] = []
    for message_id in open_ids:
        target = jobs.request_cancel(db, "turn", message_id)
        cancelled = cancelled or target.found
        if target.found and not target.held:
            settle_message(db, message_id, MessageStatus.CANCELLED)
            jobs.mark_done(db, "turn", message_id)
            settled.append(message_id)
    db.commit()
    return AgentCancelResponse(cancelled=cancelled), settled


def delete_agent_session(session: AgentSession, db: Session) -> None:
    """Delete a session and its planned run's Inputs board, leaving the
    project directory."""
    db.execute(
        delete(BoardChart).where(
            BoardChart.scope_kind == "planned",
            BoardChart.scope_id == str(session.id),
        )
    )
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


def admin_delete_session(db: Session, admin: User, session: AgentSession) -> None:
    """Delete any session on an admin's behalf, auditing an override."""
    audit_admin_delete(admin, session.project, "delete session")
    session_id = session.id
    delete_agent_session(session, db)
    logger.info("Session deleted by admin: %s by %s", session_id, admin.username)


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
    """Each of ``session_ids`` currently open (queued or streaming) assistant
    message id, for the session response's ``live_message_id``.

    At most one row per session is open, so the mapping is unambiguous.
    """
    if not session_ids:
        return {}
    rows = db.execute(
        select(AgentMessage.session_id, AgentMessage.id).where(
            AgentMessage.session_id.in_(session_ids),
            AgentMessage.status.in_(OPEN_STATUSES),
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


def study_topic(session: AgentSession) -> str | None:
    """The topic card of the tile a session was opened from, None for no tile
    and for the tiles that are not a study (import, playground)."""
    if not session.study_type:
        return None
    from pypsa_app.backend.agent.study_types import (  # noqa: PLC0415 see validate_study_type
        STUDY_TYPES,
    )

    tile = STUDY_TYPES.get(session.study_type)
    return tile.topic if tile is not None else None


def create_session(
    db: Session,
    user: User,
    project: Project,
    body: AgentSessionCreate,
) -> AgentSession:
    """Persist a new session in ``project``, create its session dir and
    scaffold its specs.yaml."""
    from pypsa_app.backend.agent.study_types import (  # noqa: PLC0415 see validate_study_type
        PLAYGROUND as PLAYGROUND_TILE,
    )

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
