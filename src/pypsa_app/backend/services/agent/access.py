"""The turn's own project access, resolved from its user rather than a request."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from pypsa_app.backend.audit import admin_override
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import Project, User
from pypsa_app.backend.policy import Access, effective_role
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.orm import Session


class ProjectAccessError(DomainError):
    """The user holds no role on the project, which looks like a missing one."""

    status_code = 404

    def __init__(self) -> None:
        super().__init__("Project not found")


def resolve_turn_access(
    db: Session, user_id: UUID, project_id: UUID, *, action: str, write: bool = True
) -> Access:
    """The ``Access`` ``user_id`` holds on ``project_id`` right now.

    Raises ``ProjectAccessError`` when there is no role at all: a disabled user,
    a removed member or a missing row. An admin acting purely through the admin
    capability is audited as ``action`` when ``write`` is set.
    """
    user = db.get(User, user_id)
    project = db.scalars(
        select(Project)
        .options(selectinload(Project.members))
        .where(Project.id == project_id)
    ).first()
    if user is None or project is None:
        raise ProjectAccessError
    access = effective_role(
        user,
        project,
        instance_visible_enabled=settings.sharing_instance_visible_enabled,
    )
    if access.role is None:
        raise ProjectAccessError
    if access.via_admin and write:
        admin_override(user, project, action)
    return access
