"""SQLite session-connection tricks shared by tests that exercise real FK
actions (``ON DELETE CASCADE`` / ``SET NULL``)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import event

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def enable_sqlite_fk_cascades(db: Session) -> None:
    """SQLite ignores FK actions (``SET NULL`` / ``CASCADE``) unless a
    connection opts in with this pragma before any transaction starts on it.

    The session's current connection is released and its engine disposed, so
    the pragma is wired onto the engine's ``connect`` event and picked up by
    the fresh connection the next statement opens. Postgres, the constraint's
    real target in server mode, enforces the action unconditionally.
    """
    db.close()
    engine = db.get_bind()
    engine.dispose()
    event.listen(
        engine,
        "connect",
        lambda dbapi_conn, _rec: dbapi_conn.execute("PRAGMA foreign_keys=ON"),
    )
