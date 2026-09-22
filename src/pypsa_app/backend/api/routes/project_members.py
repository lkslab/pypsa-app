"""Project-membership routes: list, add, change role, remove, and search for
a user to add. Mounted alongside `projects.router`, so the guard ladder and
404-before-403 semantics come from the same `require_project` dependency.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import Authorized, get_db, require_project
from pypsa_app.backend.models import Project, ProjectMember, ProjectRole
from pypsa_app.backend.schemas.auth import UserPublicResponse
from pypsa_app.backend.schemas.project import (
    MemberLookupResponse,
    ProjectMemberAdd,
    ProjectMemberListResponse,
    ProjectMemberResponse,
    ProjectMemberRoleUpdate,
)
from pypsa_app.backend.services.projects.members import (
    add_member,
    change_role,
    list_members,
    lookup_users,
    remove_member,
)
from pypsa_app.backend.settings import settings

router = APIRouter()


def _member_response(member: ProjectMember) -> ProjectMemberResponse:
    return ProjectMemberResponse(
        user=UserPublicResponse.model_validate(member.user),
        role=member.role,
        created_at=member.created_at,
    )


@router.get("/{project_id}/members")
def list_project_members(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    db: Annotated[Session, Depends(get_db)],
) -> ProjectMemberListResponse:
    """List every membership row on a project, owners first."""
    members = list_members(db, auth.model)
    return ProjectMemberListResponse(data=[_member_response(m) for m in members])


@router.post("/{project_id}/members", status_code=201)
def add_project_member(
    body: ProjectMemberAdd,
    auth: Annotated[Authorized[Project], Depends(require_project(ProjectRole.OWNER))],
    db: Annotated[Session, Depends(get_db)],
) -> ProjectMemberResponse:
    """Add a user to a project. Owner (or admin) only."""
    member = add_member(
        db, auth.model, user_id=body.user_id, role=body.role, actor=auth.user
    )
    return _member_response(member)


@router.patch("/{project_id}/members/{user_id}")
def update_project_member_role(
    user_id: UUID,
    body: ProjectMemberRoleUpdate,
    auth: Annotated[Authorized[Project], Depends(require_project(ProjectRole.OWNER))],
    db: Annotated[Session, Depends(get_db)],
) -> ProjectMemberResponse:
    """Change a member's role. Owner (or admin) only; an owner may change
    their own role too, subject to the last-owner rule."""
    member = change_role(
        db, auth.model, user_id=user_id, role=body.role, actor=auth.user
    )
    return _member_response(member)


@router.delete("/{project_id}/members/{user_id}", status_code=204)
def remove_project_member(
    user_id: UUID,
    auth: Annotated[Authorized[Project], Depends(require_project(ProjectRole.OWNER))],
    db: Annotated[Session, Depends(get_db)],
) -> None:
    """Remove a member from a project. Owner (or admin) only; an owner may
    remove themselves too, subject to the last-owner rule."""
    remove_member(db, auth.model, user_id=user_id, actor=auth.user)


@router.get("/{project_id}/members/lookup")
def lookup_project_members(
    q: Annotated[str, Query(min_length=1)],
    auth: Annotated[  # noqa: ARG001 auth dependency gates the route
        Authorized[Project], Depends(require_project(ProjectRole.OWNER))
    ],
    db: Annotated[Session, Depends(get_db)],
) -> MemberLookupResponse:
    """Search active users by username or email, to add as a member.

    Substring matching is gated behind `settings.sharing_member_lookup_enabled`;
    off, only an exact username or email match returns.
    """
    users = lookup_users(db, q, autocomplete=settings.sharing_member_lookup_enabled)
    return MemberLookupResponse(
        data=[UserPublicResponse.model_validate(u) for u in users]
    )


__all__ = ["router"]
