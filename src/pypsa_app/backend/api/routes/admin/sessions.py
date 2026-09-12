"""Admin assistant-session management routes (bypasses session privacy).

Sessions are otherwise private to their creator (``routes/agent/sessions.py``'s
``_own_session``, 404 for everyone else). This is the one door around that:
list every session across every user and project, or delete one, never
reading its messages.
"""

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from pypsa_app.backend.api.deps import (
    audit_admin_override,
    get_db,
    require_permission,
)
from pypsa_app.backend.models import (
    AgentSession,
    Permission,
    Project,
    ProjectRole,
    User,
)
from pypsa_app.backend.pagination import (
    FilteredListParams,
    apply_pagination,
    list_meta,
)
from pypsa_app.backend.policy import effective_role, satisfies
from pypsa_app.backend.schemas.agent import (
    AgentSessionAdminResponse,
    AgentSessionListResponse,
)
from pypsa_app.backend.services.agent.session import delete_agent_session

router = APIRouter()
logger = logging.getLogger(__name__)


def _load_session(db: Session, session_id: UUID) -> AgentSession:
    """A session with its project's membership rows eager-loaded for policy checks."""
    session = db.scalars(
        select(AgentSession)
        .options(joinedload(AgentSession.project).selectinload(Project.members))
        .where(AgentSession.id == session_id)
    ).first()
    if session is None:
        raise HTTPException(404, "Session not found")
    return session


@router.get("/sessions")
def list_all_sessions(
    filters: Annotated[FilteredListParams, Query()],
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.PROJECTS_MANAGE_ALL))],  # noqa: ARG001 auth dependency gates the route
) -> AgentSessionListResponse:
    """List every assistant session (admin only), across every user and project.

    Identity and placement only — never a session's messages.
    """
    query = select(AgentSession)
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


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session_admin(
    session_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.PROJECTS_MANAGE_ALL))],
) -> None:
    """Delete any assistant session (admin only)."""
    agent_session = _load_session(db, session_id)

    access = effective_role(admin, agent_session.project)
    # Audited whenever PROJECTS_MANAGE_ALL did some or all of the work: either
    # no membership row at all (via_admin, effective_role's own bypass always
    # resolves that to OWNER, which trivially satisfies every minimum), or an
    # explicit row that ranks below what this action would ordinarily need.
    if access.via_admin or not satisfies(access, ProjectRole.EDITOR):
        audit_admin_override(admin, agent_session.project, action="delete session")

    delete_agent_session(agent_session, db)
    logger.info("Session deleted by admin: %s by %s", session_id, admin.username)
