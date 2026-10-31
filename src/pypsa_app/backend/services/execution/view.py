"""The exec view a turn or a report cell run executes against."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.models import User
from pypsa_app.backend.services.runs.access import default_backend, get_user_backends
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workflows.selection import default_workflow_url

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session


def exec_payload() -> dict[str, Any] | None:
    """The turn payload's `exec` block, absent when exec is disabled instance-wide."""
    if not settings.exec_active:
        return None
    return {
        "python": settings.agent_exec_python,
        "timeout": settings.agent_exec_timeout,
        "output_cap": settings.agent_exec_output_cap,
        "default_repo_url": default_workflow_url(),
        "dryrun_timeout": settings.agent_dryrun_timeout,
        "report_run_timeout": settings.report_run_timeout,
    }


def backends_payload(db: Session, user_id: uuid.UUID) -> list[dict[str, Any]]:
    """The backends the user may run on, the one a nameless run picks flagged."""
    user = db.get(User, user_id)
    if user is None:
        return []
    available = get_user_backends(user, db)
    fallback = default_backend(available)
    return [
        {"name": b.name, "type": str(b.type), "default": b is fallback}
        for b in available
    ]
