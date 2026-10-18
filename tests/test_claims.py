"""Claim primitives: the DB clock, SKIP LOCKED, leases and advisory locks."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from pypsa_app.backend.claims import (
    SweepLock,
    claim,
    db_now,
    try_advisory_xact_lock,
)
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Instance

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


def test_claim_skips_rows_locked_by_another_session(engine_db) -> None:
    if engine_db.get_bind().dialect.name != "postgresql":
        pytest.skip("SKIP LOCKED needs postgres")
    ids = _seed(engine_db)
    stmt = select(Instance.id).where(Instance.id.in_(ids))
    with new_session() as a, new_session() as b:
        locked = set(a.scalars(claim(stmt).limit(1)))
        assert len(locked) == 1
        seen = set(b.scalars(claim(stmt)))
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
