"""The one logger every client-relevant security event goes through.

One logger name for every call site, so an operator can point a log pipeline
at ``AUDIT_LOGGER`` and get every membership change and admin override in one
stream, structured the same way regardless of which route or service emitted it.
"""

import logging
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from pypsa_app.backend.models import ComputeBackendRow, Project, User

AUDIT_LOGGER = "pypsa_app.backend.services.access.audit"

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


def audit_settings_event(
    event: Literal["settings.set", "settings.unset"],
    *,
    actor: str,
    field: str,
    editable: str,
) -> None:
    """Log one settings change at INFO. The value is never logged, since secrets are
    stored plain."""
    logger.info(
        event,
        extra={"event": event, "actor": actor, "field": field, "editable": editable},
    )


__all__ = [
    "AUDIT_LOGGER",
    "admin_override",
    "audit_backend_event",
    "audit_event",
    "audit_settings_event",
]
