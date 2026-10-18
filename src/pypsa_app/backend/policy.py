"""Project-membership policy, who can do what on a project and why.

Pure, no database session, no FastAPI, and ``project.members`` must already
be loaded. ``api/deps.py``'s ``require_project`` is the only caller that
turns a refusal into HTTP, every other module treats the ``Access`` it
returns as final.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import ColumnElement, or_

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import Project, ProjectMember, ProjectRole, UserStatus
from pypsa_app.backend.permissions import is_admin

if TYPE_CHECKING:
    from uuid import UUID

    from pypsa_app.backend.models import User

ROLE_RANK: dict[ProjectRole, int] = {
    ProjectRole.VIEWER: 1,
    ProjectRole.EDITOR: 2,
    ProjectRole.OWNER: 3,
}


@dataclass(frozen=True)
class Access:
    """The role ``user`` was resolved to hold on ``project``, and how.

    ``via_admin`` is true only when the role came from the instance-admin
    capability rather than an explicit membership row.
    """

    user: User
    project: Project
    role: ProjectRole | None
    via_admin: bool = False


def membership_role(user: User, project: Project) -> ProjectRole | None:
    """The caller's explicit membership row on ``project``, admin bypass aside.

    Reads ``project.members`` in memory rather than querying, so callers
    control how it gets loaded.
    """
    for member in project.members:
        if member.user_id == user.id:
            return member.role
    return None


def effective_role(
    user: User,
    project: Project,
    *,
    instance_visible_enabled: bool,
    scope: UUID | None = None,
) -> Access:
    """The role that actually governs ``user`` on ``project``.

    Precedence, a non-active account has no role regardless of membership or
    admin status, an explicit membership row wins over the admin bypass, and
    absent both, ``instance_visible`` grants everyone a viewer role, but only
    while ``instance_visible_enabled`` (the caller's
    ``settings.sharing_instance_visible_enabled`` read) is true.

    A set ``scope`` (a scoped credential's project) that is not this project
    leaves no role at all, whoever the user is.
    """
    if scope is not None and scope != project.id:
        return Access(user, project, role=None)

    if user.status != UserStatus.ACTIVE:
        return Access(user, project, role=None)

    role = membership_role(user, project)
    if role is not None:
        return Access(user, project, role=role)

    if is_admin(user):
        return Access(user, project, role=ProjectRole.OWNER, via_admin=True)

    if instance_visible_enabled and project.instance_visible:
        return Access(user, project, role=ProjectRole.VIEWER)

    return Access(user, project, role=None)


def resolved_role(access: Access) -> ProjectRole:
    """``access.role``, asserting it is set."""
    role = access.role
    if role is None:
        msg = "response built without a resolved role"
        raise AssertionError(msg)
    return role


def satisfies(access: Access, minimum: ProjectRole) -> bool:
    """Whether ``access`` ranks at or above ``minimum`` on the viewer<editor<owner
    ladder."""
    if access.role is None:
        return False
    return ROLE_RANK[access.role] >= ROLE_RANK[minimum]


class RoleRequiredError(DomainError):
    """The caller's role on the project ranks below what the action needs."""

    status_code = 403

    def __init__(self, minimum: ProjectRole) -> None:
        super().__init__(f"You need the {minimum.value} role on this project.")


def require(access: Access, minimum: ProjectRole) -> None:
    """Raise ``RoleRequiredError`` unless ``access`` ranks at or above ``minimum``."""
    if not satisfies(access, minimum):
        raise RoleRequiredError(minimum)


def visible_projects_clause(
    user: User, *, instance_visible_enabled: bool
) -> ColumnElement[bool]:
    """Memberships plus instance-visible projects. No admin bypass, ever.

    Deliberately not the SQL twin of ``effective_role``, admin access stays
    scoped per project through ``require_project`` instead of widening every
    listing. Assumes the caller is already active, so it skips the status
    check ``effective_role`` opens with. The ``instance_visible`` disjunct is
    dropped entirely when ``instance_visible_enabled`` is false.
    """
    membership = Project.members.any(ProjectMember.user_id == user.id)
    if not instance_visible_enabled:
        return membership
    return or_(membership, Project.instance_visible.is_(True))


__all__ = [
    "ROLE_RANK",
    "Access",
    "RoleRequiredError",
    "effective_role",
    "membership_role",
    "require",
    "resolved_role",
    "satisfies",
    "visible_projects_clause",
]
