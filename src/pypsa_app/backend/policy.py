"""Project-membership policy: who can do what on a project, and why.

Pure: no database session, no FastAPI. Takes a ``User`` and a ``Project`` with
its ``members`` already loaded and answers with an ``Access``, or builds the
SQL twin of the same question for a list query. ``api/deps.py``'s
``require_project`` is the only caller that turns a refusal into HTTP; every
other module reads the ``Access`` it hands back and never re-derives a role.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import ColumnElement, or_

from pypsa_app.backend.models import Project, ProjectMember, ProjectRole, UserStatus
from pypsa_app.backend.permissions import is_admin

if TYPE_CHECKING:
    from pypsa_app.backend.models import User

ROLE_RANK: dict[ProjectRole, int] = {
    ProjectRole.VIEWER: 1,
    ProjectRole.EDITOR: 2,
    ProjectRole.OWNER: 3,
}


@dataclass(frozen=True)
class Access:
    """The role a user was resolved to hold on a project, and how.

    ``via_admin`` is true only when the role came from the instance-admin
    capability rather than an explicit membership row, so a caller can tell
    "you may, because you administer this instance" apart from "you may,
    because you are on the project" without re-deriving it.
    """

    role: ProjectRole | None
    via_admin: bool = False


def membership_role(user: User, project: Project) -> ProjectRole | None:
    """The caller's explicit membership row on ``project``, admin bypass aside.

    Reads ``project.members`` in memory rather than querying, so the caller
    (``load_project``, the project list query) is the one that decides how
    it gets loaded.
    """
    for member in project.members:
        if member.user_id == user.id:
            return member.role
    return None


def effective_role(user: User, project: Project) -> Access:
    """The role that actually governs ``user`` on ``project``.

    A non-active account holds nothing, full stop, even if it is an admin's or
    carries a membership row: status gates sign-in-shaped capability before
    role does. An admin without a membership row resolves to owner through the
    admin capability (``via_admin=True``); one who also happens to be an
    explicit member resolves to that row's role instead, since the row is more
    specific than the blanket capability. Absent both, ``instance_visible``
    opens a viewer role to everyone; absent that too, no role at all.
    """
    if user.status != UserStatus.ACTIVE:
        return Access(role=None, via_admin=False)

    role = membership_role(user, project)
    if role is not None:
        return Access(role=role, via_admin=False)

    if is_admin(user):
        return Access(role=ProjectRole.OWNER, via_admin=True)

    if project.instance_visible:
        return Access(role=ProjectRole.VIEWER, via_admin=False)

    return Access(role=None, via_admin=False)


def satisfies(access: Access, minimum: ProjectRole) -> bool:
    """Whether ``access`` ranks at or above ``minimum`` on the viewer<editor<owner
    ladder."""
    if access.role is None:
        return False
    return ROLE_RANK[access.role] >= ROLE_RANK[minimum]


def visible_projects_clause(user: User) -> ColumnElement[bool]:
    """Memberships plus instance-visible projects. No admin bypass, ever.

    Deliberately *not* the SQL twin of ``effective_role`` for an admin: a
    listing enumerates rows in bulk, while the admin capability is meant to
    reach one project at a time, by id, through ``require_project``'s audited
    ``via_admin`` path. So an admin's ordinary list looks exactly like a
    member's, only widening once ``effective_role`` is asked about one project
    it isn't a member of. Only ever applied to an already-active caller (the
    route dependency chain enforces that first), so it skips the status check
    ``effective_role`` opens with.
    """
    return or_(
        Project.members.any(ProjectMember.user_id == user.id),
        Project.instance_visible.is_(True),
    )


__all__ = [
    "ROLE_RANK",
    "Access",
    "effective_role",
    "membership_role",
    "satisfies",
    "visible_projects_clause",
]
