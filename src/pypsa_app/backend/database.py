"""The engine, sessions, and the primitives that differ by dialect.

The engine and session factory are built on first use, so the URL can be set first.

Timestamps another process compares are written with ``db_now``, ``models.base.utcnow``
is for stamps nobody compares across processes.
"""

import asyncio
import enum
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import DateTime, Engine, Select, create_engine, event, text
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.sql.expression import FunctionElement
from sqlalchemy.sql.type_api import TypeEngine
from sqlalchemy.sql.visitors import InternalTraversal

from pypsa_app.backend import jobs_nudge
from pypsa_app.backend.observability.health import Check, healthy, unhealthy
from pypsa_app.backend.process_state import Holder
from pypsa_app.backend.settings import (
    DB_MAX_OVERFLOW,
    DB_POOL_RECYCLE,
    DB_POOL_SIZE,
    DB_POOL_TIMEOUT,
    settings,
)


def _enable_sqlite_foreign_keys(dbapi_connection: Any, _record: Any) -> None:
    """SQLite skips foreign keys and ON DELETE actions unless a connection opts in."""
    dbapi_connection.execute("PRAGMA foreign_keys=ON")


def build_engine(url: str) -> Engine:
    """SQLite gets no pool; Postgres gets the tuned one."""
    if url.startswith("sqlite"):
        engine = create_engine(
            url,
            connect_args={"check_same_thread": False, "timeout": 30},
        )
        event.listen(engine, "connect", _enable_sqlite_foreign_keys)
        return engine
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=DB_POOL_SIZE,
        max_overflow=DB_MAX_OVERFLOW,
        pool_timeout=DB_POOL_TIMEOUT,
        pool_recycle=DB_POOL_RECYCLE,
    )


engine: Holder[Engine] = Holder(
    lambda: build_engine(settings.database_url), on_reset=lambda e: e.dispose()
)


def get_engine() -> Engine:
    """The process's engine."""
    return engine.current()


def _publish_pending(session: Session) -> None:
    """Nudge the workers about the job kinds this commit enqueued."""
    for kind in sorted(session.info.pop(jobs_nudge.PENDING_KEY, ())):
        jobs_nudge.current().publish(kind)


def _drop_pending(session: Session, _previous_transaction: object) -> None:
    """A rolled-back enqueue nudges nobody."""
    session.info.pop(jobs_nudge.PENDING_KEY, None)


def _build_session_factory() -> sessionmaker[Session]:
    factory = sessionmaker(autocommit=False, autoflush=False, bind=get_engine())
    event.listen(factory, "after_commit", _publish_pending)
    # after_rollback does not fire for a transaction that never flushed.
    event.listen(factory, "after_soft_rollback", _drop_pending)
    return factory


session_factory: Holder[sessionmaker[Session]] = Holder(_build_session_factory)


def new_session() -> Session:
    """Open a session. Close it, or use it as a context manager."""
    return session_factory.current()()


def begin_write(db: Session) -> None:
    """Begin ``db``'s transaction holding the SQLite write lock, a no-op on Postgres.

    SQLite's busy timeout covers only a transaction's first lock, so a deferred one
    that reads, then writes, fails at once on a held write lock. ``db`` must have
    no transaction begun.
    """
    if db.get_bind().dialect.name != "sqlite":
        return
    if db.in_transaction():
        msg = "begin_write needs a session with no transaction begun"
        raise RuntimeError(msg)
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")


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
    MONITORS = 0x7079_7073_0000_0003
    SETUP = 0x7079_7073_0000_0004


def try_advisory_xact_lock(db: Session, key: SweepLock) -> bool:
    """Take a transaction advisory lock without waiting. Always True on SQLite."""
    if db.get_bind().dialect.name != "postgresql":
        return True
    return bool(
        db.execute(
            text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": int(key)}
        ).scalar_one()
    )


def advisory_xact_lock(db: Session, key: SweepLock) -> None:
    """Wait for a transaction advisory lock. A no-op on SQLite."""
    if db.get_bind().dialect.name != "postgresql":
        return
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": int(key)})
