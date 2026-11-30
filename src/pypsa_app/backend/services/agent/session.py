"""Agent session lifecycle outside the routes, so the project cascade can reuse it."""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING

from sqlalchemy import select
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
    OPEN_STATUSES,
    AgentMessage,
    AgentSession,
    MessageStatus,
    Project,
    ProjectRole,
    TitleSource,
)
from pypsa_app.backend.schemas.agent import (
    STUDY_SKILL,
    AgentCancelResponse,
    AgentSessionAdminResponse,
    AgentSessionListResponse,
)
from pypsa_app.backend.schemas.study import SpecsEntry
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.access.resolve import resolve_access
from pypsa_app.backend.services.agent.status import settle_message
from pypsa_app.backend.services.llm import validated_model
from pypsa_app.backend.services.study.lifecycle import open_study
from pypsa_app.backend.services.study.topics import topic_tiles
from pypsa_app.backend.workdir.paths import create_session_dir

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import User
    from pypsa_app.backend.schemas.agent import AgentSessionCreate, AgentSessionUpdate
    from pypsa_app.backend.schemas.common import FilteredListParams
    from pypsa_app.backend.services.access.policy import Access

logger = logging.getLogger(__name__)

_SESSION_FIELD_MAP: FieldMap = {}


def _stop_open_turns(
    db: Session, session: AgentSession
) -> tuple[bool, list[uuid.UUID]]:
    """Flag the session's open turn jobs, close unheld ones: (any found, closed ids)."""
    open_ids = db.scalars(
        select(AgentMessage.id).where(
            AgentMessage.session_id == session.id,
            AgentMessage.status.in_(OPEN_STATUSES),
        )
    ).all()
    found = False
    closed: list[uuid.UUID] = []
    for message_id in open_ids:
        target = jobs.request_cancel(db, "turn", message_id)
        found = found or target.found
        if target.found and not target.held:
            jobs.mark_done(db, "turn", message_id)
            closed.append(message_id)
    return found, closed


def request_cancel(
    db: Session, session: AgentSession
) -> tuple[AgentCancelResponse, list[uuid.UUID]]:
    """Flag the cancel on ``session``'s open turn's job.

    A job no worker holds is settled CANCELLED here, a held one is left to its worker.
    Also returns the ids settled here, whose log streams the caller ends.
    """
    cancelled, settled = _stop_open_turns(db, session)
    for message_id in settled:
        settle_message(db, message_id, MessageStatus.CANCELLED)
    db.commit()
    return AgentCancelResponse(cancelled=cancelled), settled


def delete_agent_session(session: AgentSession, db: Session) -> None:
    """Stop the session's open turns and delete it, leaving the project directory."""
    _stop_open_turns(db, session)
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
        {
            "project": FieldSpec(AgentSession.project_id, project_coercer),
            "parent": FieldSpec(AgentSession.parent_session_id, uuid.UUID),
        },
    )
    return list(db.scalars(query.order_by(AgentSession.updated_at.desc())))


def create_session(
    db: Session, access: Access, body: AgentSessionCreate
) -> AgentSession:
    """Persist a new session in the access's project and create its session dir."""
    require(access, ProjectRole.EDITOR)
    user, project = access.user, access.project
    tile = None
    if body.topic is not None:
        tile = next((t for t in topic_tiles(project) if t.id == body.topic), None)
        if tile is None:
            msg = f"Unknown topic '{body.topic}'"
            raise UnprocessableError(msg)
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
    )
    db.add(session)
    if tile is not None:
        db.flush()
        session.skills = [STUDY_SKILL]
        study = open_study(db, session)
        pick = SpecsEntry(
            value=tile.id,
            why=f"The user picked the {tile.title} topic on the new-chat screen.",
        )
        study.specs = {"topic_card": pick.model_dump(mode="json")}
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
    db.commit()
    db.refresh(session)
    return session
