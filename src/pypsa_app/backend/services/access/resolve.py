"""The one project-access ladder, shared by routes, the worker and admin deletes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import Project
from pypsa_app.backend.services.access.audit import admin_override
from pypsa_app.backend.services.access.policy import Access, effective_role
from pypsa_app.backend.services.accounts.auth import require_active
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import User


def load_project_for_access(db: Session, project_id: UUID) -> Project | None:
    """A project by id, with its membership rows loaded for the ladder."""
    return db.scalars(
        select(Project)
        .options(selectinload(Project.members))
        .where(Project.id == project_id)
    ).first()


def resolve_access(
    user: User | None,
    project: Project | None,
    *,
    not_found: str,
    action: str,
    write: bool,
) -> Access:
    """The role ``user`` holds on ``project``, or a refusal.

    Raises 404 for a missing project and for one the user holds no role on, so
    the two look alike. An admin who got in only through the admin role is
    audited as ``action``, unless it is a read of a project open to everyone.
    """
    user = require_active(user)
    if project is None:
        raise NotFoundError(not_found)

    instance_visible_enabled = settings.sharing_instance_visible_enabled
    access = effective_role(
        user, project, instance_visible_enabled=instance_visible_enabled
    )
    if access.role is None:
        raise NotFoundError(not_found)

    # With the setting off there is no implicit viewer, so an admin read is an override.
    project_open_to_everyone = instance_visible_enabled and project.instance_visible
    if access.via_admin and (write or not project_open_to_everyone):
        admin_override(user, project, action)
    return access


__all__ = ["load_project_for_access", "resolve_access"]
