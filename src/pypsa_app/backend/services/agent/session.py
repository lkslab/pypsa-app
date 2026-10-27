"""Agent session lifecycle outside the routes, so the project cascade can reuse it."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select, update
from sqlalchemy.orm import joinedload

from pypsa_app.backend import jobs
from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.listing import (
    FieldMap,
    FieldSpec,
    apply_filter_to_query,
    apply_pagination,
    list_meta,
    project_coercer,
)
from pypsa_app.backend.models import (
    DEFAULT_SESSION_NAME,
    AgentMessage,
    AgentSession,
    MessageStatus,
    Project,
    ProjectRole,
    Report,
    TitleSource,
    utcnow,
)
from pypsa_app.backend.schemas.agent import (
    AgentCancelResponse,
    AgentSessionAdminResponse,
    AgentSessionListResponse,
)
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.access.resolve import resolve_access
from pypsa_app.backend.services.agent.llm import agent_capability
from pypsa_app.backend.services.agent.status import OPEN_STATUSES, settle_message
from pypsa_app.backend.services.agent.versions import active_messages
from pypsa_app.backend.workdir.paths import create_session_dir

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import User
    from pypsa_app.backend.schemas.agent import AgentSessionCreate, AgentSessionUpdate
    from pypsa_app.backend.schemas.common import FilteredListParams
    from pypsa_app.backend.services.access.policy import Access

logger = logging.getLogger(__name__)

_SESSION_FIELD_MAP: FieldMap = {}

TITLE_MAX_LENGTH = 80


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
    """Delete a session, leaving the project directory."""
    db.delete(session)
    db.commit()


def admin_delete_session(db: Session, admin: User, session: AgentSession) -> None:
    """Delete any session on an admin's behalf, auditing an override."""
    resolve_access(
        admin,
        session.project,
        not_found="Session not found",
        action="delete session",
        write=True,
    )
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


def _session_with_members(db: Session, session_id: uuid.UUID) -> AgentSession | None:
    """A session with its project's membership rows, so the ladder never lazy-loads."""
    return db.scalars(
        select(AgentSession)
        .options(joinedload(AgentSession.project).selectinload(Project.members))
        .where(AgentSession.id == session_id)
    ).first()


def get_own_session(db: Session, user: User, session_id: uuid.UUID) -> AgentSession:
    """The session, 404 unless the caller created it.

    Private even to an admin, who goes through ``get_session_for_admin``.
    """
    session = _session_with_members(db, session_id)
    if session is None or session.user_id != user.id:
        msg = "Session not found"
        raise NotFoundError(msg)
    return session


def get_session_for_admin(db: Session, session_id: uuid.UUID) -> AgentSession:
    """Any session with its project's members eager-loaded, or a 404."""
    session = _session_with_members(db, session_id)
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
        raise UnprocessableError(msg)
    return model


def bound_report_id(db: Session, project: Project, report_id: uuid.UUID) -> uuid.UUID:
    """Validate a session-creation ``report_id`` belongs to ``project``.

    Raises ``NotFoundError`` for an unknown id and for another project's.
    """
    report = db.get(Report, report_id)
    if report is None or report.project_id != project.id:
        msg = "Report not found"
        raise NotFoundError(msg)
    return report.id


def create_session(
    db: Session, access: Access, body: AgentSessionCreate
) -> AgentSession:
    """Persist a new session in the access's project and create its session dir.

    The EDITOR gate runs first, so a viewer never learns whether a report id is valid.
    """
    require(access, ProjectRole.EDITOR)
    user, project = access.user, access.project
    report_id = (
        bound_report_id(db, project, body.report_id)
        if body.report_id is not None
        else None
    )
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
        report_id=report_id,
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    create_session_dir(project, session.id)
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
