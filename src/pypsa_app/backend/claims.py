"""Row claiming across api instances: the DB clock, SKIP LOCKED and advisory locks.

Every staleness comparison and lease write uses ``db_now`` so instances with
skewed clocks agree. SQLite (local mode, one process) compiles the row lock away;
its serialised writers keep a claim single-winner anyway.
"""

import enum
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, DateTime, Select, func, or_, select, text, update
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import InstrumentedAttribute, Session
from sqlalchemy.sql.expression import FunctionElement
from sqlalchemy.sql.type_api import TypeEngine
from sqlalchemy.sql.visitors import InternalTraversal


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

    On SQLite ``FOR UPDATE`` compiles away: there is a single writer at a time,
    so a claim stays correct, but nothing is skipped.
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
    """Lease the due rows matching ``where``, returning ``{id: lease token}``, committed.

    A row is due when ``column`` is NULL or not after the DB clock. The lease is
    stamped into ``column`` in the same statement, then committed at once: a lease
    only excludes other instances once it is visible, so the caller's own
    transaction must not stay open around the work it protects. The returned
    token is the stamped value, which ``renew_claim`` later uses to prove the
    lease is still this caller's.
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

    Returns the new token, or None when the row no longer carries ours: the
    lease lapsed and another instance claimed it, so the caller must leave the
    row alone. The conditional UPDATE is the whole fence, a single statement
    that either matches or does not.
    """
    table = column.class_.__table__
    col = table.c[column.key]
    if db.get_bind().dialect.name == "sqlite":
        # SQLite keeps the stamp as text at millisecond resolution, so a bound
        # datetime (microseconds) would never compare equal; match on the text.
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
