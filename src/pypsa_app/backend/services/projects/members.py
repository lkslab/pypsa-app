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

from pypsa_app.backend.audit import audit_event
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import (
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserStatus,
)
from pypsa_app.backend.policy import ROLE_RANK
from pypsa_app.backend.schemas.auth import UserPublicResponse
from pypsa_app.backend.schemas.project import (
    MemberLookupResponse,
    ProjectMemberListResponse,
    ProjectMemberResponse,
)
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.orm import Session

# Below this length, lookup only matches a query exactly, no substring scan.
_MIN_AUTOCOMPLETE_QUERY_LEN = 2


class MembershipError(DomainError):
    """A membership add/change/remove was refused. Status is per refusal."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail, status_code=status_code)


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


def member_response(member: ProjectMember) -> ProjectMemberResponse:
    """``member`` as the membership list shows it."""
    return ProjectMemberResponse(
        user=UserPublicResponse.model_validate(member.user),
        role=member.role,
        created_at=member.created_at,
    )


def list_members(db: Session, project: Project) -> ProjectMemberListResponse:
    """Every membership row on ``project``, owners first, then by join order."""
    members = db.scalars(
        select(ProjectMember)
        .options(joinedload(ProjectMember.user))
        .where(ProjectMember.project_id == project.id)
    ).all()
    ordered = sorted(members, key=lambda m: (-ROLE_RANK[m.role], m.created_at))
    return ProjectMemberListResponse(data=[member_response(m) for m in ordered])


def add_member(
    db: Session, project: Project, *, user_id: UUID, role: ProjectRole, actor: User
) -> ProjectMemberResponse:
    """Add a user to a project at ``role``.

    A pending or disabled user can still be added, membership is independent
    of whether they can currently sign in; that gates at request time, not
    here.
    """
    user = db.get(User, user_id)
    if user is None:
        raise MembershipError(404, "User not found")
    if _get_member(db, project, user_id) is not None:
        raise MembershipError(409, "User is already a member")

    member = ProjectMember(project_id=project.id, user_id=user_id, role=role)
    db.add(member)
    db.commit()
    db.refresh(member)

    audit_event(
        "member.added",
        actor=actor,
        project=project,
        subject_id=str(user_id),
        role=role.value,
    )
    return member_response(member)


def change_role(
    db: Session, project: Project, *, user_id: UUID, role: ProjectRole, actor: User
) -> ProjectMemberResponse:
    """Change an existing member's role.

    Refuses to demote a project's only owner. An owner may change their own
    role, subject to the same last-owner rule.
    """
    member = _get_member(db, project, user_id)
    if member is None:
        raise MembershipError(404, "Not a member")

    old_role = member.role
    if (
        old_role == ProjectRole.OWNER
        and role != ProjectRole.OWNER
        and _owner_count(db, project) == 1
    ):
        raise MembershipError(409, "A project needs at least one owner")

    member.role = role
    db.commit()
    db.refresh(member)

    audit_event(
        "member.role_changed",
        actor=actor,
        project=project,
        subject_id=str(user_id),
        role=role.value,
        old_role=old_role.value,
    )
    return member_response(member)


def remove_member(db: Session, project: Project, *, user_id: UUID, actor: User) -> None:
    """Remove a member. An owner may remove themselves, subject to the same
    last-owner rule as everyone else."""
    member = _get_member(db, project, user_id)
    if member is None:
        raise MembershipError(404, "Not a member")
    if member.role == ProjectRole.OWNER and _owner_count(db, project) == 1:
        raise MembershipError(409, "A project needs at least one owner")

    role = member.role
    db.delete(member)
    db.commit()

    audit_event(
        "member.removed",
        actor=actor,
        project=project,
        subject_id=str(user_id),
        role=role.value,
    )


def lookup_users(db: Session, q: str) -> MemberLookupResponse:
    """Active users a project owner can add, matched by username or email.

    An exact case-insensitive match on either field always qualifies; with
    ``settings.sharing_member_lookup_enabled`` and a query of at least two characters, a
    case-insensitive substring match on either field also qualifies. Results
    are capped at 10 and ordered by username either way.
    """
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
    "MembershipError",
    "add_member",
    "change_role",
    "list_members",
    "lookup_users",
    "member_response",
    "remove_member",
]
