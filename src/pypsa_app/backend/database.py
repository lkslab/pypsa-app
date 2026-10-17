"""The engine and session factory, built on first use rather than on import.

Deferred because importing a module should not open a connection pool to
whatever `settings.database_url` happened to say at import time. A test, a CLI
command or alembic can set the URL first and still get the real objects.
"""

import asyncio
from functools import lru_cache
from typing import TYPE_CHECKING

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from pypsa_app.backend.settings import (
    DB_MAX_OVERFLOW,
    DB_POOL_RECYCLE,
    DB_POOL_SIZE,
    DB_POOL_TIMEOUT,
    settings,
)

if TYPE_CHECKING:
    from pypsa_app.backend.observability.health import Check

# The probe builders are imported inside the checks below: `health` still
# imports this module for the legacy `_check_database`, and a top-level import
# back would be a cycle. The imports move to the top with that legacy code.


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """The process's engine. SQLite gets no pool; Postgres gets the tuned one."""
    if settings.database_url.startswith("sqlite"):
        return create_engine(
            settings.database_url,
            connect_args={"check_same_thread": False},
        )
    return create_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=DB_POOL_SIZE,
        max_overflow=DB_MAX_OVERFLOW,
        pool_timeout=DB_POOL_TIMEOUT,
        pool_recycle=DB_POOL_RECYCLE,
    )


@lru_cache(maxsize=1)
def _session_factory() -> sessionmaker[Session]:
    return sessionmaker(autocommit=False, autoflush=False, bind=get_engine())


def new_session() -> Session:
    """Open a session. Close it, or use it as a context manager."""
    return _session_factory()()


class Base(DeclarativeBase):
    pass


def check_database() -> "Check":
    """A `SELECT 1` through a fresh session, the database health verdict."""
    from pypsa_app.backend.observability.health import (  # noqa: PLC0415 -- cycle through legacy health imports, hoisted in Task 2
        healthy,
        unhealthy,
    )

    try:
        with new_session() as session:
            session.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 -- reported in the check, not re-raised
        return unhealthy(str(exc))
    return healthy()


class DatabaseProbe:
    name = "database"

    async def check(self) -> "Check":
        return await asyncio.to_thread(check_database)
