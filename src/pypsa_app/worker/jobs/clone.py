"""The `clone` job entry: one project's workflow clone, settled on the project row."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import TASK_ATTEMPTS_CAP
from pypsa_app.backend.models import Project
from pypsa_app.backend.services.projects.workflow import clone_workflow
from pypsa_app.backend.utils.errors import sanitize_error
from pypsa_app.worker.jobs.attempts import open_attempts

if TYPE_CHECKING:
    import uuid

logger = logging.getLogger(__name__)


def _fail(project_id: uuid.UUID, error: str) -> None:
    """Record the failure on the project, if it still exists, and close the job."""
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is not None:
            project.workflow_error = error
        jobs.mark_done(db, "clone", project_id)
        db.commit()


def entry(project_id: uuid.UUID) -> int:
    """Clone the project's workflow and close the job, 0 meaning it is settled."""
    with new_session() as db:
        if db.get(Project, project_id) is None:
            jobs.mark_done(db, "clone", project_id)
            db.commit()
            return 0
    attempts = open_attempts("clone", project_id)
    if attempts > TASK_ATTEMPTS_CAP:
        logger.warning(
            "Clone gave up after %d attempts",
            attempts,
            extra={"project_id": str(project_id)},
        )
        _fail(project_id, f"gave up after {attempts} attempts")
        return 0
    try:
        clone_workflow(project_id)
    except Exception as exc:
        logger.warning(
            "Clone failed", extra={"project_id": str(project_id)}, exc_info=True
        )
        _fail(project_id, sanitize_error(exc))
        return 0
    with new_session() as db:
        jobs.mark_done(db, "clone", project_id)
        db.commit()
    return 0
