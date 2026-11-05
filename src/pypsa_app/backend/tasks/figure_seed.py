"""Queue the `seed_figures` task: a solved record's first Results board.

A record's board is seeded once per record version, the moment the record
finishes converting (`annotations.queue_record_followups`) and again by the
network listing as catch-up. A run's Compare board is seeded once per state
of all its solved records: when the run's outputs have all converted
(`annotations.queue_run_followups`) and by the listing, never per record,
since every seeding reads every member. The task runs the figure ranker in seed mode
(`services/agent/figures/rank.py`), with the decision model when one is
configured and from the prior alone otherwise. It shares the annotation's
job group, so it runs after the record's sector classification when both
are queued together (lkslab/pypsa-app#495).
"""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.record import record_version
from pypsa_app.backend.models import Run, Task, TaskStatus
from pypsa_app.backend.services.networks.store import optional_network
from pypsa_app.backend.services.tasks.queue import enqueue_task
from recordstats.views import has_results

if TYPE_CHECKING:
    from pathlib import Path
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.network import NetworkEntry

logger = logging.getLogger(__name__)

__all__ = ["RETRY_AFTER", "queue_due_seeds", "queue_seeds", "seed_key"]

RETRY_AFTER = timedelta(minutes=10)


def seed_key(project_id: object, path: str, version: str) -> str:
    """A fixed-length idempotency key, within `Task.idempotency_key`'s column."""
    digest = hashlib.sha256(f"{project_id}:{path}:{version}".encode()).hexdigest()
    return f"figure-seed:{digest}"


def _due(project: Project, entry: NetworkEntry) -> Path | None:
    """The record to seed: ready and solved, else None."""
    if entry.state != "ready":
        return None
    record = optional_network(project, entry.path)
    if record is None:
        return None
    try:
        solved = has_results(record)
    except Exception:  # noqa: BLE001 - an unreadable record seeds nothing
        logger.debug("record at %s not readable for seeding", entry.path)
        return None
    return record if solved else None


def queue_due_seeds(
    db: Session,
    project: Project,
    entries: list[NetworkEntry],
    *,
    compare: bool = True,
) -> int:
    """Queue a seeding for each ready, solved record not yet seeded at its
    version, and, with `compare`, for the Compare board of each run with two
    or more solved scenarios at their versions, returning how many were
    queued. A failed seeding is queued again after `RETRY_AFTER`. A caller
    holding one record of a run passes `compare=False`: the run's state is
    its members together, and a key hashed off one of them would queue one
    seeding per record."""
    queued = 0
    runs: dict[UUID, list[str]] = {}
    for entry in entries:
        record = _due(project, entry)
        if record is None:
            continue
        if entry.run_id is not None:
            runs.setdefault(entry.run_id, []).append(f"{entry.path}={entry.version}")
        key = seed_key(project.id, entry.path, record_version(record))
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
    if not compare:
        return queued
    return queued + _queue_compare_seeds(db, project, runs)


def _queue_compare_seeds(
    db: Session, project: Project, runs: dict[UUID, list[str]]
) -> int:
    """Queue each run's Compare board seeding, once per state of its solved
    records: the key is read off the listing, so a run already seeded at
    that state costs one lookup, not a reading of its networks."""
    # imported here: the comparison's members read the bundle and the run
    # store, which import this module's callers
    from pypsa_app.backend.services.agent.figures.compare_seed import (  # noqa: PLC0415
        compare_seed_key,
        queue_compare_seed,
    )
    from pypsa_app.backend.services.agent.planned_run import (  # noqa: PLC0415
        compare_members,
    )

    queued = 0
    for run_id, states in sorted(runs.items(), key=lambda kv: str(kv[0])):
        state = hashlib.sha256(",".join(sorted(states)).encode()).hexdigest()[:16]
        if _existing(db, compare_seed_key(project.id, run_id, state)) is not None:
            continue
        run = db.get(Run, run_id)
        if run is None or run.project_id != project.id:
            continue
        try:
            members = compare_members(db, project, run)
        except Exception:  # noqa: BLE001 - an unreadable run seeds nothing
            logger.debug("run %s not readable for a comparison", run_id)
            continue
        if len(members) < 2:  # noqa: PLR2004 a comparison is of two or more
            continue
        if queue_compare_seed(db, project, run, state) is not None:
            queued += 1
    return queued


def _existing(db: Session, key: str) -> Task | None:
    return db.scalar(select(Task).where(Task.idempotency_key == key))


def _enqueue(db: Session, project: Project, entry: NetworkEntry, key: str) -> Task:
    return enqueue_task(
        db,
        kind="seed_figures",
        project=project,
        payload={"project_id": str(project.id), "path": entry.path},
        label=f"Seed the Results board of {entry.name}",
        idempotency_key=key,
        # The annotation's group: a seed queued with the classification runs
        # after it, so paradigm-2 plots see the classified sectors.
        group_key=f"annotate:{project.id}",
    )


def queue_seeds(
    project: Project, entries: list[NetworkEntry], *, compare: bool = True
) -> int:
    """`queue_due_seeds` on a session of its own, for a thread."""
    with new_session() as db:
        return queue_due_seeds(db, project, entries, compare=compare)
