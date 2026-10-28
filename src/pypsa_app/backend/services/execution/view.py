"""The exec view a turn or a report cell run executes against."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project, User
from pypsa_app.backend.services.networks.store import (
    optional_network,
    scan_project_networks,
)
from pypsa_app.backend.services.runs.access import default_backend, get_user_backends
from pypsa_app.backend.services.runs.live import live_run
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


def project_networks_payload(project: Project) -> list[dict[str, str]]:
    """A project's ready networks keyed by record path, as the agent-facing list.

    The scan commits verdicts on its own session, so a caller holding a write lock must
    call it first.
    """
    payload: list[dict[str, str]] = []
    with new_session() as scan_db:
        entries = scan_project_networks(scan_db, project, live=True).entries
    for entry in entries:
        if entry.state != "ready":
            continue
        # A record deleted since the scan drops its entry, not the payload.
        record = optional_network(project, entry.path)
        if record is not None:
            payload.append(
                {"path": entry.path, "name": entry.name, "record_path": str(record)}
            )
    return payload


def live_run_id(db: Session, project_id: uuid.UUID) -> str | None:
    """The id of the run live on the project, or None when idle.

    Its presence makes the agent mount the workdir read-only for the call.
    """
    project = db.get(Project, project_id)
    run = live_run(db, project) if project is not None else None
    return str(run.id) if run is not None else None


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
