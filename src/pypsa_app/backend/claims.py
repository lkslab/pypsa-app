"""Row claiming across api instances: the DB clock, SKIP LOCKED and advisory locks.

Every staleness comparison and lease write uses ``db_now`` so instances with
skewed clocks agree. SQLite (local mode, one process) compiles the row lock away;
its serialised writers keep a claim single-winner anyway.
"""

import enum
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, DateTime, Select, or_, select, text, update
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


def claim_due(
    db: Session,
    column: InstrumentedAttribute[object],
    where: ColumnElement[bool],
    lease: timedelta,
    *,
    limit: int | None = None,
) -> list[uuid.UUID]:
    """Lease the due rows matching ``where`` and return their ids, committed.

    A row is due when ``column`` is NULL or not after the DB clock. The lease is
    stamped into ``column`` in the same statement, then committed at once: a lease
    only excludes other instances once it is visible, so the caller's own
    transaction must not stay open around the work it protects.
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
        .returning(table.c.id)
    )
    ids = list(db.execute(stmt).scalars())
    db.commit()
    return ids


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
