"""The instance-admin capability table.

Project-scoped authorization, who can read or modify a project and its
contents, lives in ``policy.py``. This file covers only whether a user's
``UserRole`` carries one of the fixed admin capabilities.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.models import Permission, UserRole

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

    The single bypass resource-ownership and project-role checks defer to,
    since an admin implicitly holds every instance capability.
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
