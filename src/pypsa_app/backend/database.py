"""The engine, sessions, and the primitives that differ by dialect.

The engine and session factory are built on first use rather than on import, so
importing a module does not open a connection pool to whatever
`settings.database_url` happened to say at that time. A test, a CLI command or
alembic can set the URL first and still get the real objects.

Clock rule: a timestamp another process compares against is written with
``db_now``, so skewed clocks agree. ``models.base.utcnow`` is for stamps nobody
compares across processes (a report's optimistic token, display columns).
"""

import asyncio
import enum
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Any

from sqlalchemy import DateTime, Engine, Select, create_engine, event, text
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.sql.expression import FunctionElement
from sqlalchemy.sql.type_api import TypeEngine
from sqlalchemy.sql.visitors import InternalTraversal

from pypsa_app.backend import jobs_nudge
from pypsa_app.backend.observability.health import Check, healthy, unhealthy
from pypsa_app.backend.settings import (
    DB_MAX_OVERFLOW,
    DB_POOL_RECYCLE,
    DB_POOL_SIZE,
    DB_POOL_TIMEOUT,
    settings,
)


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """The process's engine. SQLite gets no pool; Postgres gets the tuned one."""
    if settings.database_url.startswith("sqlite"):
        return create_engine(
            settings.database_url,
            connect_args={"check_same_thread": False, "timeout": 30},
        )
    return create_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=DB_POOL_SIZE,
        max_overflow=DB_MAX_OVERFLOW,
        pool_timeout=DB_POOL_TIMEOUT,
        pool_recycle=DB_POOL_RECYCLE,
    )


def _publish_pending(session: Session) -> None:
    """Nudge the workers about the job kinds this commit enqueued."""
    for kind in sorted(session.info.pop(jobs_nudge.PENDING_KEY, ())):
        jobs_nudge.current().publish(kind)


def _drop_pending(session: Session, _previous_transaction: object) -> None:
    """A rolled-back enqueue nudges nobody."""
    session.info.pop(jobs_nudge.PENDING_KEY, None)


@lru_cache(maxsize=1)
def _session_factory() -> sessionmaker[Session]:
    factory = sessionmaker(autocommit=False, autoflush=False, bind=get_engine())
    event.listen(factory, "after_commit", _publish_pending)
    # after_rollback does not fire for a transaction that never flushed.
    event.listen(factory, "after_soft_rollback", _drop_pending)
    return factory


def new_session() -> Session:
    """Open a session. Close it, or use it as a context manager."""
    return _session_factory()()


def check_database() -> Check:
    """Health verdict from a `SELECT 1` through a fresh session."""
    try:
        with new_session() as session:
            session.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 -- reported in the check, not re-raised
        return unhealthy(str(exc))
    return healthy()


class DatabaseProbe:
    name = "database"

    async def check(self) -> Check:
        return await asyncio.to_thread(check_database)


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


def for_update_skip_locked[S: Select[Any]](stmt: S) -> S:
    """Lock the selected rows, skipping those another transaction holds.

    SQLite compiles ``FOR UPDATE`` away, its single writer keeps the claim correct.
    """
    return stmt.with_for_update(skip_locked=True)


class SweepLock(enum.IntEnum):
    """Advisory lock keys, fixed int64s so every instance contends on the same ones."""

    REAPER = 0x7079_7073_0000_0001
    RECONCILE = 0x7079_7073_0000_0002


def try_advisory_xact_lock(db: Session, key: SweepLock) -> bool:
    """Take a transaction advisory lock without waiting. Always True on SQLite."""
    if db.get_bind().dialect.name != "postgresql":
        return True
    return bool(
        db.execute(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": int(key)}
        ).scalar_one()
    )
