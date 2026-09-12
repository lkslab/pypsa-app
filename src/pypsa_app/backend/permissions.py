"""Permission utilities for access control."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import ColumnElement, Select, and_, case, func, or_

from pypsa_app.backend.models import (
    Network,
    Permission,
    Project,
    Run,
    UserRole,
    Visibility,
)

if TYPE_CHECKING:
    from pypsa_app.backend.models import User


_ROLE_PERMISSIONS: dict[UserRole, set[Permission]] = {
    UserRole.ADMIN: {
        Permission.USERS_MANAGE,
        Permission.BACKENDS_MANAGE,
        Permission.SYSTEM_MANAGE,
        Permission.PROJECTS_MANAGE_ALL,
    },
    UserRole.MEMBER: set(),
}


def is_admin(user: User) -> bool:
    """Whether ``user`` holds the instance admin role.

    The one bypass check resource ownership and visibility rules defer to,
    now that ``NETWORKS_MANAGE_ALL``/``RUNS_MANAGE_ALL`` are gone: an admin
    holds every instance capability, so this is equivalent to holding any of
    them, and reads better at a resource-ownership call site than naming one.
    """
    return user.role == UserRole.ADMIN


def get_role_permissions() -> dict[UserRole, set[Permission]]:
    return _ROLE_PERMISSIONS


def get_user_permissions(user: User) -> set[Permission]:
    return _ROLE_PERMISSIONS.get(user.role, set())


def permission_names_for_role(role: UserRole | str) -> list[str]:
    """The permission strings a role carries, for serialization.

    Takes the role rather than the user so the schema layer can call it without
    a model instance — which is what keeps models from importing this module.
    """
    if isinstance(role, str):
        try:
            role = UserRole(role)
        except ValueError:
            return []
    return sorted(p.value for p in _ROLE_PERMISSIONS.get(role, set()))


def has_permission(user: User, permission: Permission) -> bool:
    return permission in get_user_permissions(user)


def effective_visibility(resource: Network | Run | Project) -> Visibility:
    """The visibility that actually governs a resource.

    A project has no project of its own, so it answers with its column. For its
    members the rule lives on the model (ProjectScoped), where serialization
    reads it too.
    """
    if isinstance(resource, Project):
        return resource.visibility
    return resource.effective_visibility


def join_project[T: Select[Any]](query: T, model: type[Network | Run]) -> T:
    """Outerjoin the owning project, so effective_visibility_clause can read it.

    Every query filtering on that clause needs this first, and an outer join
    keeps the unattached rows in.
    """
    return query.outerjoin(Project, model.project_id == Project.id)


def effective_visibility_clause(model: type[Network | Run]) -> ColumnElement[bool]:
    """The SQL twin of effective_visibility, for list and public-read queries.

    An attached row is public only when its project is, an unattached one only
    when its own column is, so a list agrees with can_access row by row. Written
    out rather than as a coalesce because an unresolvable project has to fail
    closed here too, and a missing join row makes the second arm NULL, not true.
    """
    return or_(
        and_(model.project_id.is_(None), model.visibility == Visibility.PUBLIC),
        Project.visibility == Visibility.PUBLIC,
    )


def effective_visibility_column(
    model: type[Network | Run],
) -> ColumnElement[Visibility]:
    """The effective visibility as a value, for filtering a list on it.

    Needs join_project on the query, like the clause above. A missing join row
    reads private, so the filter agrees with what serialization reports.
    """
    return case(
        (model.project_id.is_(None), model.visibility),
        else_=func.coalesce(Project.visibility, Visibility.PRIVATE.value),
    )


def can_access(user: User, resource: Network | Run | Project) -> bool:
    """Can user view this resource? True if public, owner, or admin."""
    return (
        effective_visibility(resource) == Visibility.PUBLIC
        or resource.user_id == user.id
        or is_admin(user)
    )


def can_modify(user: User, resource: Network | Run | Project) -> bool:
    """Can user modify this resource? True if owner or admin."""
    return resource.user_id == user.id or is_admin(user)
