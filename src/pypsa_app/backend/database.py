"""The engine and session factory, built on first use rather than on import.

Deferred because importing a module should not open a connection pool to
whatever `settings.database_url` happened to say at import time. A test, a CLI
command or alembic can set the URL first and still get the real objects.
"""

import asyncio
from functools import lru_cache

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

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
    # after_rollback skips a transaction that never flushed; this one does not.
    event.listen(factory, "after_soft_rollback", _drop_pending)
    return factory


def new_session() -> Session:
    """Open a session. Close it, or use it as a context manager."""
    return _session_factory()()


class Base(DeclarativeBase):
    pass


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
