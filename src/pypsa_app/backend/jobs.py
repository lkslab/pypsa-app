"""Job primitives: enqueue, lease renewal, reclaim, release, done, cancel, pruning.

Lease, heartbeat, cancel flag, attempts and done_at are written only here and in
``claims.claim_job``, the business row keeps the domain status.
"""

import uuid
from collections.abc import Sequence
from datetime import timedelta
from typing import NamedTuple

from sqlalchemy import and_, case, delete, select, update
from sqlalchemy.orm import Session

from pypsa_app.backend.claims import JOB_LEASE, db_now
from pypsa_app.backend.jobs_nudge import PENDING_KEY
from pypsa_app.backend.models import Job, Task
from pypsa_app.backend.settings import JobKind

JOB_RETENTION = timedelta(days=1)
RUN_ATTEMPTS_CAP = 5
TASK_ATTEMPTS_CAP = 3


class CancelTarget(NamedTuple):
    found: bool
    held: bool  # a live lease: a worker is executing it and must be told


def enqueue(
    db: Session, kind: JobKind, ref_id: uuid.UUID, *, group_key: str | None
) -> Job:
    """Add an open job row. The caller commits it with the business row.

    The commit nudges the workers about ``kind``, a rollback drops the nudge.
    """
    job = Job(kind=kind, ref_id=ref_id, group_key=group_key)
    db.add(job)
    db.info.setdefault(PENDING_KEY, set()).add(kind)
    return job


def renew(
    db: Session, job_id: uuid.UUID, claimed_by: uuid.UUID, lease: timedelta = JOB_LEASE
) -> bool | None:
    """Extend a held lease, committed, returning the cancel flag.

    None means the job is done or another instance re-claimed it.
    """
    stmt = (
        update(Job)
        .where(
            Job.id == job_id,
            Job.claimed_by == claimed_by,
            Job.done_at.is_(None),
            Job.lease_until > db_now(),
        )
        .values(lease_until=db_now(lease), heartbeat_at=db_now())
        .returning(Job.cancel_requested)
        .execution_options(synchronize_session=False)
    )
    cancel = db.execute(stmt).scalar_one_or_none()
    db.commit()
    return None if cancel is None else bool(cancel)


def reclaim(
    db: Session, job_id: uuid.UUID, claimed_by: uuid.UUID, lease: timedelta = JOB_LEASE
) -> bool:
    """Re-acquire a lapsed lease ``claimed_by`` still holds, committed, failing once
    another instance claimed the row.
    """
    result = db.execute(
        update(Job)
        .where(Job.id == job_id, Job.claimed_by == claimed_by, Job.done_at.is_(None))
        .values(lease_until=db_now(lease), heartbeat_at=db_now())
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return bool(result.rowcount)  # type: ignore[attr-defined]


def release(
    db: Session,
    job_ids: Sequence[uuid.UUID],
    claimed_by: uuid.UUID,
    *,
    handover: bool = False,
) -> int:
    """Expire leases ``claimed_by`` holds so another worker adopts them, committed.

    A ``handover`` is a graceful stop and gives the claim's attempt back, so only
    crashes count against the attempts cap.
    """
    if not job_ids:
        return 0
    values: dict[str, object] = {"lease_until": db_now()}
    if handover:
        values["attempts"] = case((Job.attempts > 0, Job.attempts - 1), else_=0)
    result = db.execute(
        update(Job)
        .where(Job.id.in_(job_ids), Job.claimed_by == claimed_by, Job.done_at.is_(None))
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return int(result.rowcount)  # type: ignore[attr-defined]


def mark_done(db: Session, kind: JobKind, ref_id: uuid.UUID) -> bool:
    """Close the open job row of ``(kind, ref_id)``. The caller commits."""
    result = db.execute(
        update(Job)
        .where(Job.kind == kind, Job.ref_id == ref_id, Job.done_at.is_(None))
        .values(done_at=db_now())
        .execution_options(synchronize_session=False)
    )
    return bool(result.rowcount)  # type: ignore[attr-defined]


def request_cancel(db: Session, kind: JobKind, ref_id: uuid.UUID) -> CancelTarget:
    """Flag the open job row for cancellation. The caller commits."""
    held = and_(Job.claimed_by.is_not(None), Job.lease_until > db_now())
    row = db.execute(
        update(Job)
        .where(Job.kind == kind, Job.ref_id == ref_id, Job.done_at.is_(None))
        .values(cancel_requested=True)
        .returning(held)
        .execution_options(synchronize_session=False)
    ).first()
    if row is None:
        return CancelTarget(found=False, held=False)
    return CancelTarget(found=True, held=bool(row[0]))


def open_job(db: Session, kind: JobKind, ref_id: uuid.UUID) -> Job | None:
    """The open job row of ``(kind, ref_id)``, if any."""
    return db.scalar(
        select(Job).where(Job.kind == kind, Job.ref_id == ref_id, Job.done_at.is_(None))
    )


def prune(db: Session, older_than: timedelta = JOB_RETENTION) -> int:
    """Delete done jobs and finished tasks past ``older_than``. The caller commits."""
    cutoff = db_now(-older_than)
    jobs = db.execute(
        delete(Job)
        .where(Job.done_at < cutoff)
        .execution_options(synchronize_session=False)
    )
    tasks = db.execute(
        delete(Task)
        .where(Task.finished_at < cutoff)
        .execution_options(synchronize_session=False)
    )
    return int(jobs.rowcount) + int(tasks.rowcount)  # type: ignore[attr-defined]
