"""Admin assistant-session management routes, bypassing session privacy.

Sessions are otherwise private to their creator. This is the one door around
that, listing every session across every user and project, or deleting one,
never reading its messages.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    get_db,
    require_permission,
)
from pypsa_app.backend.models import Permission, User
from pypsa_app.backend.schemas.agent import AgentSessionListResponse
from pypsa_app.backend.schemas.common import FilteredListParams
from pypsa_app.backend.services.agent.session import (
    admin_delete_session,
    get_session_for_admin,
    list_sessions_page,
)

router = APIRouter()


@router.get("/sessions")
def list_all_sessions(
    filters: Annotated[FilteredListParams, Query()],
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.PROJECTS_MANAGE_ALL))],  # noqa: ARG001 auth dependency gates the route
) -> AgentSessionListResponse:
    """List every assistant session (admin only), across every user and project.

    Identity and placement only, never a session's messages.
    """
    return list_sessions_page(db, filters)


@router.delete("/sessions/{session_id}", status_code=204)
def delete_session_admin(
    session_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    admin: Annotated[User, Depends(require_permission(Permission.PROJECTS_MANAGE_ALL))],
) -> None:
    """Delete any assistant session (admin only)."""
    admin_delete_session(db, admin, get_session_for_admin(db, session_id))
