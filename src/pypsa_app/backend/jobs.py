"""Job primitives: enqueue, lease renewal, reclaim, release, done, cancel, pruning.

Lease, cancel flag, attempts and done_at are written only here, the
business row keeps the domain status.
"""

import uuid
from collections.abc import Collection, Sequence
from datetime import timedelta
from typing import NamedTuple

from sqlalchemy import Select, and_, case, delete, exists, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from pypsa_app.backend.database import db_now, for_update_skip_locked
from pypsa_app.backend.jobs_nudge import PENDING_KEY
from pypsa_app.backend.models import Job, Task
from pypsa_app.backend.settings import JobKind

LEASE: dict[JobKind, timedelta] = {
    "turn": timedelta(seconds=30),
    "cell_run": timedelta(seconds=30),
    "run": timedelta(seconds=60),
    "task": timedelta(seconds=60),
}
"""How long a claim or renewal holds a job; a lapsed lease is what marks it stale."""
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
    db: Session, job_id: uuid.UUID, claimed_by: uuid.UUID, lease: timedelta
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
        .values(lease_until=db_now(lease))
        .returning(Job.cancel_requested)
        .execution_options(synchronize_session=False)
    )
    cancel = db.execute(stmt).scalar_one_or_none()
    db.commit()
    return None if cancel is None else bool(cancel)


def reclaim(
    db: Session, job_id: uuid.UUID, claimed_by: uuid.UUID, lease: timedelta
) -> bool:
    """Re-acquire a lapsed lease ``claimed_by`` still holds, committed, failing once
    another instance claimed the row.
    """
    result = db.execute(
        update(Job)
        .where(Job.id == job_id, Job.claimed_by == claimed_by, Job.done_at.is_(None))
        .values(lease_until=db_now(lease))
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


def _next_job(
    kinds: Collection[JobKind], exclude: Collection[uuid.UUID] = ()
) -> Select[tuple[uuid.UUID]]:
    """Oldest due open job of ``kinds``, not in ``exclude``, with a free group."""
    held = aliased(Job)
    group_busy = exists().where(
        held.group_key == Job.group_key,
        held.claimed_by.is_not(None),
        held.done_at.is_(None),
        held.id != Job.id,
    )
    return (
        select(Job.id)
        .where(
            Job.done_at.is_(None),
            Job.kind.in_(kinds),
            or_(Job.lease_until.is_(None), Job.lease_until <= db_now()),
            ~group_busy,
            *([Job.id.not_in(exclude)] if exclude else []),
        )
        .order_by(Job.created_at, Job.id)
        .limit(1)
    )


def claim_job(
    db: Session,
    *,
    kinds: Collection[JobKind],
    claimed_by: uuid.UUID,
    exclude: Collection[uuid.UUID] = (),
) -> Job | None:
    """Lease the oldest due job of ``kinds`` to ``claimed_by`` for its kind's ``LEASE``,
    committed.

    ``exclude`` ids are never candidates, and a group_key admits one held row at a time
    (``uq_jobs_group_held``). ``db`` must have no transaction begun, a SQLite claim
    taking the write lock up front. The returned row is detached with its values
    loaded, so reading it never begins a transaction.
    """
    sqlite = db.get_bind().dialect.name == "sqlite"
    if sqlite:
        if db.in_transaction():
            msg = "claim_job needs a session with no transaction begun"
            raise RuntimeError(msg)
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    candidate = _next_job(kinds, exclude)
    if not sqlite:
        candidate = for_update_skip_locked(candidate)
    stmt = (
        update(Job)
        .where(
            Job.id == candidate.scalar_subquery() if sqlite else Job.id.in_(candidate)
        )
        .values(
            claimed_by=claimed_by,
            lease_until=case(
                *[(Job.kind == kind, db_now(lease)) for kind, lease in LEASE.items()]
            ),
            attempts=Job.attempts + 1,
        )
        .returning(Job)
        .execution_options(synchronize_session=False, populate_existing=True)
    )
    try:
        job = db.execute(stmt).scalars().one_or_none()
        if job is not None:
            db.expunge(job)
        db.commit()
    except IntegrityError:
        db.rollback()
        return None
    return job
