"""The stuck-run sweep, the net for runs no worker will settle.

``sweep_stuck_runs`` fails a run left QUEUED with an unclaimed or lapsed ``jobs`` row
while no worker serves runs, and a RUNNING run past ``run_max_duration``, through
``transition`` so the first writer wins. One replica at a time runs it under
``SweepLock.RUN_LIMITS``, from the tick (``tasks/tick.py``).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import TYPE_CHECKING, NamedTuple

from sqlalchemy import exists, or_, select

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.runs.callback import PendingCallback

from pypsa_app.backend.claims import SweepLock, db_now, try_advisory_xact_lock
from pypsa_app.backend.database import new_session
from pypsa_app.backend.liveness import live_worker_exists
from pypsa_app.backend.models import Job, Run, RunStatus
from pypsa_app.backend.services.runs.control import stop_job
from pypsa_app.backend.services.runs.status import (
    REASON_NO_WORKER,
    REASON_TIMED_OUT,
    transition,
)
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)


class _Swept(NamedTuple):
    """What one sweep hands back for the post-commit steps."""

    callbacks: list[PendingCallback]
    to_stop: list[uuid.UUID]


def _sweep_stuck(db: Session) -> _Swept:
    """Fail queue-aged and over-long rows through ``transition``, one transaction."""
    out = _Swept([], [])

    candidates: list[tuple[Run, RunStatus, str, bool]] = []
    if not live_worker_exists(db, "run"):
        queue_cutoff = db_now(-timedelta(seconds=settings.run_max_queue_age))
        unserved = exists().where(
            Job.kind == "run",
            Job.ref_id == Run.id,
            Job.done_at.is_(None),
            or_(Job.claimed_by.is_(None), Job.lease_until <= db_now()),
        )
        candidates += [
            (row, RunStatus.QUEUED, REASON_NO_WORKER, False)
            for row in db.scalars(
                select(Run).where(
                    Run.status == RunStatus.QUEUED,
                    Run.created_at < queue_cutoff,
                    unserved,
                )
            )
        ]
    duration_cutoff = db_now(-timedelta(seconds=settings.run_max_duration))
    candidates += [
        (row, RunStatus.RUNNING, REASON_TIMED_OUT, True)
        for row in db.scalars(
            select(Run).where(
                Run.status == RunStatus.RUNNING,
                Run.started_at < duration_cutoff,
            )
        )
    ]
    for row, only_from, reason, stop in candidates:
        run_id = row.id
        won = transition(
            db, run_id, RunStatus.FAILED, reason=reason, only_from=only_from
        )
        if won is None:
            continue
        if won.callback is not None:
            out.callbacks.append(won.callback)
        if stop:
            out.to_stop.append(run_id)
    return out


def _sweep_locked() -> _Swept | None:
    """Run the sweep while holding the advisory lock, None when another holds it."""
    with new_session() as db:
        if not try_advisory_xact_lock(db, SweepLock.RUN_LIMITS):
            return None
        result = _sweep_stuck(db)
        db.commit()
        return result


async def sweep_stuck_runs() -> list[PendingCallback]:
    """Fail QUEUED rows past the queue age cap and RUNNING rows past the duration cap.

    Queue age applies only while no instance serving runs is live, and to rows whose
    open job is unclaimed or holds a lapsed lease. A timed-out run's job is stopped
    after the commit, best-effort and isolated per run. Returns the callbacks for the
    caller to send.
    """
    swept = await asyncio.to_thread(_sweep_locked)
    if swept is None:
        return []
    for run_id in swept.to_stop:
        try:
            await asyncio.to_thread(stop_job, run_id)
        except Exception:
            logger.warning(
                "Failed to stop job for forced-terminal run %s",
                run_id,
                exc_info=True,
            )
    return swept.callbacks


__all__ = ["sweep_stuck_runs"]
