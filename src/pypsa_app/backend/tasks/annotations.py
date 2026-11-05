"""Queueing sector classifications: one `annotate` task per record that lacks one.

A record's classification is queued the moment its conversion finishes
(`queue_record_followups`, called by the store) and again by the network
listing, which catches up every ready record whose `sectors` annotation is
missing or was written for an earlier version of the record, when a decision
model is configured. The key carries the record's version, so a record is
classified once; a failed classification (the decision model unreachable) is
queued again after `RETRY_AFTER`.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.record import record_version
from pypsa_app.backend.models import Task, TaskStatus
from pypsa_app.backend.services.agent.llm import (
    decision_model,
    resolve_decision_connection,
)
from pypsa_app.backend.services.charts.sector_annotation import annotation_current
from pypsa_app.backend.services.networks.store import optional_network
from pypsa_app.backend.services.tasks.queue import enqueue_task

if TYPE_CHECKING:
    from pathlib import Path
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.network import NetworkEntry

logger = logging.getLogger(__name__)

RETRY_AFTER = timedelta(minutes=10)


def annotate_key(project_id: object, path: str, version: str) -> str:
    """A fixed-length idempotency key, within `Task.idempotency_key`'s column."""
    digest = hashlib.sha256(f"{project_id}:{path}:{version}".encode()).hexdigest()
    return f"network-annotate:{digest}"


def _due(project: Project, entry: NetworkEntry) -> Path | None:
    if entry.state != "ready":
        return None
    record = optional_network(project, entry.path)
    if record is None or annotation_current(record):
        return None
    return record


def queue_due_annotations(
    db: Session, project: Project, entries: list[NetworkEntry]
) -> int:
    """Queue a classification for each ready record without a current one,
    returning how many were queued. Nothing is queued without a decision
    model and a connection to reach it on."""
    if decision_model(db) is None or resolve_decision_connection(db) is None:
        return 0
    queued = 0
    for entry in entries:
        record = _due(project, entry)
        if record is None:
            continue
        key = annotate_key(project.id, entry.path, record_version(record))
        task = _existing(db, key)
        if task is None:
            _enqueue(db, project, entry, key)
            queued += 1
            continue
        if (
            task.status is TaskStatus.FAILED
            and task.finished_at is not None
            and datetime.now(UTC) - task.finished_at.replace(tzinfo=UTC) > RETRY_AFTER
        ):
            retry = f"{key}:{int(task.finished_at.timestamp())}"
            if _existing(db, retry) is None:
                _enqueue(db, project, entry, retry)
                queued += 1
    return queued


def _existing(db: Session, key: str) -> Task | None:
    return db.scalar(select(Task).where(Task.idempotency_key == key))


def _enqueue(db: Session, project: Project, entry: NetworkEntry, key: str) -> Task:
    return enqueue_task(
        db,
        kind="annotate",
        project=project,
        payload={"project_id": str(project.id), "path": entry.path},
        label=f"Classify carriers of {entry.name}",
        idempotency_key=key,
        group_key=f"annotate:{project.id}",
    )


def queue_annotations(project: Project, entries: list[NetworkEntry]) -> int:
    """`queue_due_annotations` on a session of its own, for a thread."""
    with new_session() as db:
        return queue_due_annotations(db, project, entries)


def queue_record_followups(project: Project, path: str) -> None:
    """Queue what a freshly converted record at `path` is due: its sector
    classification, then its Results board's seeding; not its run's Compare
    board, which `queue_run_followups` seeds once the run's outputs have all
    converted. Called by the store at the end of a conversion, so nothing
    here may fail it: a failure to queue is logged and the listing queues
    the record later.
    """
    try:
        from pypsa_app.backend.services.networks.store import (  # noqa: PLC0415
            scan_project_networks,
        )
        from pypsa_app.backend.tasks.figure_seed import (  # noqa: PLC0415
            queue_seeds,
        )

        entries = [
            entry
            for entry in scan_project_networks(project, live=False).entries
            if entry.path == path
        ]
        queue_annotations(project, entries)
        queue_seeds(project, entries, compare=False)
    except Exception:
        logger.warning(
            "Queueing follow-ups for a converted network failed",
            extra={"project_id": str(project.id), "path": path},
            exc_info=True,
        )


def queue_run_followups(project: Project, run_id: UUID) -> None:
    """Queue what a run whose outputs have all converted is due: the seeding
    of its Compare board, keyed off every member's version, so one task reads
    the run's networks once, after their classifications and Results boards
    in the same job group. Called by the run job before the run settles, so
    nothing here may fail it; the listing queues the run later otherwise.
    """
    try:
        from pypsa_app.backend.services.networks.store import (  # noqa: PLC0415
            scan_project_networks,
        )
        from pypsa_app.backend.tasks.figure_seed import (  # noqa: PLC0415
            queue_seeds,
        )

        entries = [
            entry
            for entry in scan_project_networks(project, live=False).entries
            if entry.run_id == run_id
        ]
        queue_seeds(project, entries)
    except Exception:
        logger.warning(
            "Queueing follow-ups for a run's networks failed",
            extra={"project_id": str(project.id), "run_id": str(run_id)},
            exc_info=True,
        )


__all__ = [
    "RETRY_AFTER",
    "annotate_key",
    "queue_annotations",
    "queue_due_annotations",
    "queue_record_followups",
]
