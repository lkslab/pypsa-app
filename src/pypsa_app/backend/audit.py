"""The one logger every client-relevant security event goes through.

A dedicated logger name, distinct from the module a call site happens to live
in, so an operator can point a log pipeline at "pypsa_app.backend.audit" and
get every membership change and admin override in one stream, structured the
same way regardless of which route or service emitted it.
"""

import logging
from typing import TYPE_CHECKING

from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.policy import effective_role, satisfies
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from pypsa_app.backend.models import ComputeBackendRow, Project, User

AUDIT_LOGGER = "pypsa_app.backend.audit"

logger = logging.getLogger(AUDIT_LOGGER)


def audit_event(
    event: str, *, actor: "User", project: "Project", **fields: str
) -> None:
    """Log one audit event at INFO, keyed by its name plus actor and project.

    ``event`` doubles as the log message, so filtering the audit logger by
    message is enough to isolate one kind of event.
    """
    logger.info(
        event,
        extra={
            "event": event,
            "actor_id": str(actor.id),
            "project_id": str(project.id),
            **fields,
        },
    )


def admin_override(actor: "User", project: "Project", action: str) -> None:
    """An admin resolved project access purely through the admin capability,
    with no membership row of their own on it."""
    audit_event("admin.override", actor=actor, project=project, action=action)


def audit_admin_delete(admin: "User", project: "Project", action: str) -> None:
    """Audit an admin's delete when it goes beyond what their own role allows.

    `via_admin` is checked explicitly: it resolves to OWNER, so `satisfies`
    alone would pass for an admin acting only through the admin capability.
    """
    access = effective_role(
        admin,
        project,
        instance_visible_enabled=settings.sharing_instance_visible_enabled,
    )
    if access.via_admin or not satisfies(access, ProjectRole.EDITOR):
        admin_override(admin, project, action=action)


def audit_backend_event(
    event: str, *, actor: "User", backend: "ComputeBackendRow", **fields: str
) -> None:
    """Log one audit event at INFO, keyed by its name plus actor and backend."""
    logger.info(
        event,
        extra={
            "event": event,
            "actor_id": str(actor.id),
            "backend_id": str(backend.id),
            **fields,
        },
    )


__all__ = [
    "AUDIT_LOGGER",
    "admin_override",
    "audit_admin_delete",
    "audit_backend_event",
    "audit_event",
]
