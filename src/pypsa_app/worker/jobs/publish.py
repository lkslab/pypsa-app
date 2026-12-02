"""The `publish` job entry: snapshot a project until no request is left.

One job per project, coalescing every request that arrives while it runs. A
failure never closes it: the job exits failed, or snoozed while a run is live, and
the worker holds it back by its backoff, so no slot sleeps. A bucket outage costs
delay, never a run's result.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from sqlalchemy import func, select

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project, StorePublishRequest
from pypsa_app.backend.services.projects.publish import publish_project
from pypsa_app.backend.services.runs.live import live_run

if TYPE_CHECKING:
    import uuid

logger = logging.getLogger(__name__)


def _settled(project_id: uuid.UUID) -> bool:
    """Close the job when no request is left, under the lock requests insert under."""
    with new_session() as db:
        db.scalar(select(Project.id).where(Project.id == project_id).with_for_update())
        left = db.scalar(
            select(func.count(StorePublishRequest.id)).where(
                StorePublishRequest.project_id == project_id
            )
        )
        if left:
            db.rollback()
            return False
        jobs.mark_done(db, "publish", project_id)
        db.commit()
        return True


def _waiting_for_live_run(project_id: uuid.UUID) -> bool:
    """Snooze, open and unclaimed, while a run is live or queued, so the job neither
    starves the run nor strands requests."""
    with new_session() as db:
        project = db.scalar(
            select(Project).where(Project.id == project_id).with_for_update()
        )
        waiting = project is not None and live_run(db, project) is not None
        db.rollback()
        return waiting


def _loop(project_id: uuid.UUID) -> bool:
    """Publish until no request is left. False when it stepped aside for a run."""
    while True:
        if _waiting_for_live_run(project_id):
            return False
        publish_project(project_id)
        if _settled(project_id):
            return True


def entry(project_id: uuid.UUID) -> int:
    """Publish the project's requests and close the job, returning settled, snooze for
    a live run, or failed."""
    try:
        settled = _loop(project_id)
    except Exception:
        logger.exception(
            "Publishing failed, the worker retries after its backoff",
            extra={"project_id": str(project_id)},
        )
        return jobs.Outcome.FAILED
    return jobs.Outcome.SETTLED if settled else jobs.Outcome.SNOOZE
