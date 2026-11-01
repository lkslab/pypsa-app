"""Project-membership service: add, promote/demote, remove and search members.

Ownership lives only in ``project_members`` rows (no per-project creator
column), so the only invariant here, no owner-less project, is enforced by
counting membership rows rather than reading a stored "owner" field off the
project itself.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, or_, select
from sqlalchemy.orm import joinedload

from pypsa_app.backend.errors import ConflictError, NotFoundError
from pypsa_app.backend.models import (
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserStatus,
)
from pypsa_app.backend.schemas.auth import UserPublicResponse
from pypsa_app.backend.schemas.project import (
    MemberLookupResponse,
    ProjectMemberListResponse,
    ProjectMemberResponse,
)
from pypsa_app.backend.services.access.audit import audit_event
from pypsa_app.backend.services.access.policy import ROLE_RANK, require
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access

# Below this length, lookup only matches a query exactly, no substring scan.
_MIN_AUTOCOMPLETE_QUERY_LEN = 2


def _escape_like(value: str) -> str:
    r"""Escape SQL LIKE wildcards, backslash the escape char (set in `escape=`)."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _get_member(db: Session, project: Project, user_id: UUID) -> ProjectMember | None:
    """The membership row for ``user_id`` on ``project``, or None."""
    return db.get(ProjectMember, (project.id, user_id))


def _owner_count(db: Session, project: Project) -> int:
    """How many OWNER rows ``project`` currently has."""
    return (
        db.scalar(
            select(func.count())
            .select_from(ProjectMember)
            .where(
                ProjectMember.project_id == project.id,
                ProjectMember.role == ProjectRole.OWNER,
            )
        )
        or 0
    )


def ensure_owner(project: Project, user_id: UUID) -> None:
    """Add ``user_id`` as owner unless already one, the caller commits."""
    if any(member.user_id == user_id for member in project.members):
        return
    project.members.append(ProjectMember(user_id=user_id, role=ProjectRole.OWNER))


def list_members(db: Session, project: Project) -> ProjectMemberListResponse:
    """Every membership row on ``project``, owners first, then by join order."""
    members = db.scalars(
        select(ProjectMember)
        .options(joinedload(ProjectMember.user))
        .where(ProjectMember.project_id == project.id)
    ).all()
    ordered = sorted(members, key=lambda m: (-ROLE_RANK[m.role], m.created_at))
    return ProjectMemberListResponse(
        data=[ProjectMemberResponse.model_validate(m) for m in ordered]
    )


def add_member(
    db: Session, access: Access, *, user_id: UUID, role: ProjectRole
) -> ProjectMemberResponse:
    """Add a user to a project at ``role``.

    A pending or disabled user can still be added, membership is independent
    of whether they can currently sign in; that gates at request time, not
    here.
    """
    require(access, ProjectRole.OWNER)
    project = access.project
    user = db.get(User, user_id)
    if user is None:
        msg = "User not found"
        raise NotFoundError(msg)
    if _get_member(db, project, user_id) is not None:
        msg = "User is already a member"
        raise ConflictError(msg)

    member = ProjectMember(project_id=project.id, user_id=user_id, role=role)
    db.add(member)
    db.commit()
    db.refresh(member)

    audit_event(
        "member.added",
        actor=access.user,
        project=project,
        subject_id=str(user_id),
        role=role.value,
    )
    return ProjectMemberResponse.model_validate(member)


def change_role(
    db: Session, access: Access, *, user_id: UUID, role: ProjectRole
) -> ProjectMemberResponse:
    """Change an existing member's role.

    Refuses to demote a project's only owner. An owner may change their own
    role, subject to the same last-owner rule.
    """
    require(access, ProjectRole.OWNER)
    project = access.project
    member = _get_member(db, project, user_id)
    if member is None:
        msg = "Not a member"
        raise NotFoundError(msg)

    old_role = member.role
    if (
        old_role == ProjectRole.OWNER
        and role != ProjectRole.OWNER
        and _owner_count(db, project) == 1
    ):
        msg = "A project needs at least one owner"
        raise ConflictError(msg)

    member.role = role
    db.commit()
    db.refresh(member)

    audit_event(
        "member.role_changed",
        actor=access.user,
        project=project,
        subject_id=str(user_id),
        role=role.value,
        old_role=old_role.value,
    )
    return ProjectMemberResponse.model_validate(member)


def remove_member(db: Session, access: Access, *, user_id: UUID) -> None:
    """Remove a member. An owner may remove themselves, subject to the same
    last-owner rule as everyone else."""
    require(access, ProjectRole.OWNER)
    project = access.project
    member = _get_member(db, project, user_id)
    if member is None:
        msg = "Not a member"
        raise NotFoundError(msg)
    if member.role == ProjectRole.OWNER and _owner_count(db, project) == 1:
        msg = "A project needs at least one owner"
        raise ConflictError(msg)

    role = member.role
    db.delete(member)
    db.commit()

    audit_event(
        "member.removed",
        actor=access.user,
        project=project,
        subject_id=str(user_id),
        role=role.value,
    )


def lookup_users(db: Session, access: Access, q: str) -> MemberLookupResponse:
    """Active users an owner can add, matched by username or email, capped at 10."""
    require(access, ProjectRole.OWNER)
    q = q.strip()
    if not q:
        return MemberLookupResponse(data=[])

    exact = _escape_like(q)
    conditions = [
        User.username.ilike(exact, escape="\\"),
        User.email.ilike(exact, escape="\\"),
    ]
    if settings.sharing_member_lookup_enabled and len(q) >= _MIN_AUTOCOMPLETE_QUERY_LEN:
        substring = f"%{_escape_like(q)}%"
        conditions += [
            User.username.ilike(substring, escape="\\"),
            User.email.ilike(substring, escape="\\"),
        ]

    users = db.scalars(
        select(User)
        .where(User.status == UserStatus.ACTIVE, or_(*conditions))
        .order_by(User.username)
        .limit(10)
    ).all()
    return MemberLookupResponse(
        data=[UserPublicResponse.model_validate(u) for u in users]
    )


__all__ = [
    "add_member",
    "change_role",
    "list_members",
    "lookup_users",
    "remove_member",
]
