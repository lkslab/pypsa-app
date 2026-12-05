"""The database module: health probe, the DB clock, SKIP LOCKED, advisory locks and
the SQLite write lock."""

import sqlite3
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, OperationalError

from pypsa_app.backend import database
from pypsa_app.backend.database import (
    DatabaseProbe,
    SweepLock,
    begin_write,
    check_database,
    db_now,
    for_update_skip_locked,
    new_session,
    try_advisory_xact_lock,
)
from pypsa_app.backend.models import Instance, ProjectMember, ProjectRole
from tests.support.settings import settings_override


@pytest.fixture
def _isolated_database(tmp_path: Path) -> None:
    settings_override(data_dir=str(tmp_path))


@pytest.mark.usefixtures("_isolated_database")
def test_check_database_is_healthy_against_sqlite() -> None:
    assert check_database() == {"status": "healthy", "detail": ""}


@pytest.mark.usefixtures("_isolated_database")
async def test_database_probe_reports_the_error_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _raise_new_session() -> Any:
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(database, "new_session", _raise_new_session)

    check = await DatabaseProbe().check()

    assert DatabaseProbe.name == "database"
    assert check["status"] == "unhealthy"
    assert "connection refused" in check["detail"]


@pytest.mark.usefixtures("_isolated_database")
def test_sqlite_connections_enforce_foreign_keys() -> None:
    with database.get_engine().connect() as conn:
        assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1


@pytest.mark.usefixtures("_isolated_database")
def test_a_member_of_a_missing_project_is_rejected() -> None:
    from pypsa_app.backend.models import Base

    Base.metadata.create_all(database.get_engine())
    with new_session() as db:
        db.add(
            ProjectMember(
                project_id=uuid.uuid4(), user_id=uuid.uuid4(), role=ProjectRole.OWNER
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()


N = 6


def _seed(db) -> set[uuid.UUID]:
    """Instances double as claimable rows."""
    ids = {uuid.uuid4() for _ in range(N)}
    for i in ids:
        db.add(
            Instance(
                id=i,
                started_at=db.scalar(select(db_now())),
                heartbeat_at=db.scalar(select(db_now())),
                hostname="h",
                pid=1,
            )
        )
    db.commit()
    return ids


def test_db_now_offset(engine_db) -> None:
    base = engine_db.scalar(select(db_now()))
    later = engine_db.scalar(select(db_now(timedelta(seconds=60))))
    assert timedelta(seconds=55) < later - base < timedelta(seconds=65)


def test_for_update_skip_locked_skips_rows_locked_by_another_session(engine_db) -> None:
    if engine_db.get_bind().dialect.name != "postgresql":
        pytest.skip("SKIP LOCKED needs postgres")
    ids = _seed(engine_db)
    stmt = select(Instance.id).where(Instance.id.in_(ids))
    with new_session() as a, new_session() as b:
        locked = set(a.scalars(for_update_skip_locked(stmt).limit(1)))
        assert len(locked) == 1
        seen = set(b.scalars(for_update_skip_locked(stmt)))
        assert seen == ids - locked


def test_advisory_lock_excludes_until_commit(engine_db) -> None:
    if engine_db.get_bind().dialect.name != "postgresql":
        with new_session() as a:
            assert try_advisory_xact_lock(a, SweepLock.REAPER)
        return
    with new_session() as a, new_session() as b:
        assert try_advisory_xact_lock(a, SweepLock.REAPER)
        assert not try_advisory_xact_lock(b, SweepLock.REAPER)
        a.commit()
        assert try_advisory_xact_lock(b, SweepLock.REAPER)
        b.commit()


def test_begin_write_keeps_a_read_then_write_transaction_from_a_racing_writer(
    engine_db,
) -> None:
    if engine_db.get_bind().dialect.name != "sqlite":
        pytest.skip("only SQLite takes the write lock itself")
    engine_db.execute(text("CREATE TABLE scratch (v INTEGER)"))
    engine_db.commit()
    path = engine_db.get_bind().url.database
    with new_session() as db, sqlite3.connect(path, timeout=0) as other:
        begin_write(db)
        # A savepoint that only reads, as the turn sink's publish request does.
        with db.begin_nested():
            db.execute(text("SELECT count(*) FROM scratch")).scalar_one()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            other.execute("INSERT INTO scratch VALUES (2)")
        db.execute(text("INSERT INTO scratch VALUES (1)"))
        db.commit()
    assert engine_db.execute(text("SELECT v FROM scratch")).scalars().all() == [1]


def test_begin_write_refuses_a_session_with_a_transaction_begun(engine_db) -> None:
    if engine_db.get_bind().dialect.name != "sqlite":
        pytest.skip("only SQLite takes the write lock itself")
    engine_db.execute(select(1))
    with pytest.raises(RuntimeError, match="no transaction begun"):
        begin_write(engine_db)
    engine_db.rollback()


def test_db_engine_is_the_process_engine(db_engine) -> None:
    from pypsa_app.backend.database import get_engine, new_session

    with new_session() as session:
        assert session.get_bind() is db_engine
    assert get_engine() is db_engine
