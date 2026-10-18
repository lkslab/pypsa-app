"""Row claiming across api instances: the DB clock, SKIP LOCKED and advisory locks.

Staleness comparisons and lease writes use ``db_now`` so skewed clocks agree.
"""

import enum
import uuid
from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import (
    ColumnElement,
    DateTime,
    Select,
    exists,
    func,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import InstrumentedAttribute, Session, aliased
from sqlalchemy.sql.expression import FunctionElement
from sqlalchemy.sql.type_api import TypeEngine
from sqlalchemy.sql.visitors import InternalTraversal

from pypsa_app.backend.models import Job
from pypsa_app.backend.settings import JobKind

JOB_LEASE = timedelta(seconds=60)


class db_now(FunctionElement[datetime]):  # noqa: N801 - reads as a SQL function
    """Naive UTC from the database clock, shifted by ``offset``."""

    type: TypeEngine[datetime] = DateTime()
    inherit_cache = True
    # Part of the cache key, or a cached statement replays the first offset.
    _traverse_internals: list[tuple[str, InternalTraversal]] = [  # noqa: RUF012
        ("seconds", InternalTraversal.dp_plain_obj)
    ]

    def __init__(self, offset: timedelta = timedelta(0)) -> None:
        super().__init__()
        self.seconds = offset.total_seconds()


@compiles(db_now, "postgresql")
def _db_now_postgresql(element: db_now, compiler: object, **kw: object) -> str:
    del compiler, kw
    return f"(timezone('UTC', now()) + interval '{element.seconds:f} seconds')"


@compiles(db_now)
def _db_now_default(element: db_now, compiler: object, **kw: object) -> str:
    del compiler, kw
    # strftime with %f keeps millisecond resolution, which datetime() drops.
    return f"strftime('%Y-%m-%d %H:%M:%f', 'now', '{element.seconds:+f} seconds')"


def claim[S: Select[Any]](stmt: S) -> S:
    """Lock the selected rows, skipping those another transaction holds.

    SQLite compiles ``FOR UPDATE`` away, its single writer keeps the claim correct.
    """
    return stmt.with_for_update(skip_locked=True)


def claim_due_leases(
    db: Session,
    column: InstrumentedAttribute[object],
    where: ColumnElement[bool],
    lease: timedelta,
    *,
    limit: int | None = None,
) -> dict[uuid.UUID, datetime]:
    """Lease the due rows matching ``where``, returning ``{id: token}``, committed.

    Due means ``column`` is NULL or not after the DB clock. Commits at once, since
    a lease only excludes others once visible. ``renew_claim`` fences on the token.
    """
    table = column.class_.__table__
    due_stmt = select(table.c.id).where(
        where, or_(column.is_(None), column <= db_now())
    )
    if limit is not None:
        due_stmt = due_stmt.limit(limit)
    stmt = (
        update(table)
        .where(table.c.id.in_(claim(due_stmt)))
        .values({column.key: db_now(lease)})
        .returning(table.c.id, table.c[column.key])
    )
    leases = {row_id: token for row_id, token in db.execute(stmt)}  # noqa: C416 - Row is not a 2-tuple for mypy
    db.commit()
    return leases


def claim_due(
    db: Session,
    column: InstrumentedAttribute[object],
    where: ColumnElement[bool],
    lease: timedelta,
    *,
    limit: int | None = None,
) -> list[uuid.UUID]:
    """``claim_due_leases`` for callers that only need the ids."""
    return list(claim_due_leases(db, column, where, lease, limit=limit))


def renew_claim(
    db: Session,
    column: InstrumentedAttribute[object],
    row_id: uuid.UUID,
    token: datetime,
    lease: timedelta,
) -> datetime | None:
    """Re-stamp a lease only while ``column`` still holds ``token``, committed.

    Returns the new token, or None when another instance has claimed the row since.
    """
    table = column.class_.__table__
    col = table.c[column.key]
    if db.get_bind().dialect.name == "sqlite":
        # SQLite stamps are millisecond text, a microsecond datetime never matches.
        stamp = f"{token:%Y-%m-%d %H:%M:%S}.{token.microsecond // 1000:03d}"
        held: ColumnElement[bool] = func.strftime("%Y-%m-%d %H:%M:%f", col) == stamp
    else:
        held = col == token
    stmt = (
        update(table)
        .where(table.c.id == row_id, held)
        .values({column.key: db_now(lease)})
        .returning(col)
    )
    renewed = db.execute(stmt).scalar_one_or_none()
    db.commit()
    return renewed


def _next_job(
    kinds: Collection[JobKind], exclude: Collection[uuid.UUID] = ()
) -> Select[tuple[uuid.UUID]]:
    """Oldest due open job of ``kinds`` outside ``exclude``, its group free of held rows."""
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
    lease: timedelta = JOB_LEASE,
    exclude: Collection[uuid.UUID] = (),
) -> Job | None:
    """Lease the oldest due job of ``kinds`` to ``claimed_by``, committed.

    ``exclude`` ids are never candidates, so a worker skips jobs it still runs.

    A group_key admits one held row at a time, backed by ``uq_jobs_group_held``.
    SQLite opens the write transaction first and claims in one UPDATE; Postgres
    locks the candidate with SKIP LOCKED, and a group race loses on the index.
    ``db`` must have no transaction begun.
    """
    sqlite = db.get_bind().dialect.name == "sqlite"
    if sqlite and not db.in_transaction():
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    candidate = _next_job(kinds, exclude)
    if not sqlite:
        candidate = claim(candidate)
    stmt = (
        update(Job)
        .where(
            Job.id == candidate.scalar_subquery() if sqlite else Job.id.in_(candidate)
        )
        .values(
            claimed_by=claimed_by,
            lease_until=db_now(lease),
            heartbeat_at=db_now(),
            attempts=Job.attempts + 1,
        )
        .returning(Job)
        .execution_options(synchronize_session=False, populate_existing=True)
    )
    try:
        job = db.execute(stmt).scalars().one_or_none()
        db.commit()
    except IntegrityError:
        db.rollback()
        return None
    return job


class SweepLock(enum.IntEnum):
    """Advisory lock keys, fixed int64s so every instance contends on the same ones."""

    REAPER = 0x7079_7073_0000_0001
    RUN_LIMITS = 0x7079_7073_0000_0002


def try_advisory_xact_lock(db: Session, key: SweepLock) -> bool:
    """Take a transaction advisory lock without waiting. Always True on SQLite."""
    if db.get_bind().dialect.name != "postgresql":
        return True
    return bool(
        db.execute(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": int(key)}
        ).scalar_one()
    )
