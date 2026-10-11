"""Claim primitives: the DB clock, SKIP LOCKED, leases and advisory locks."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from pypsa_app.backend.claims import (
    SweepLock,
    claim,
    claim_due,
    claim_due_leases,
    db_now,
    renew_claim,
    try_advisory_xact_lock,
)
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Instance

N = 6


def _seed(db, *, due: bool = True) -> set[uuid.UUID]:
    """Instances double as claimable rows: heartbeat_at is the lease column."""
    ids = {uuid.uuid4() for _ in range(N)}
    for i in ids:
        db.add(
            Instance(
                id=i,
                started_at=db.scalar(select(db_now())),
                heartbeat_at=db.scalar(select(db_now(timedelta(0 if due else 3600)))),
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


def test_claim_due_is_single_winner_sequentially(engine_db) -> None:
    ids = _seed(engine_db)
    where = Instance.id.in_(ids)
    first = claim_due(engine_db, Instance.heartbeat_at, where, timedelta(minutes=5))
    assert set(first) == ids
    again = claim_due(engine_db, Instance.heartbeat_at, where, timedelta(minutes=5))
    assert again == []


def test_renew_claim_only_matches_the_holders_token(engine_db) -> None:
    ids = _seed(engine_db)
    where = Instance.id.in_(ids)
    tokens = claim_due_leases(
        engine_db, Instance.heartbeat_at, where, timedelta(minutes=5)
    )
    assert set(tokens) == ids
    row_id, token = next(iter(tokens.items()))

    renewed = renew_claim(
        engine_db, Instance.heartbeat_at, row_id, token, timedelta(minutes=10)
    )
    assert renewed is not None
    assert renewed > token
    # The old token is dead once the lease moved on: another claimer's stamp
    # would fail our fence the same way.
    assert (
        renew_claim(
            engine_db, Instance.heartbeat_at, row_id, token, timedelta(minutes=10)
        )
        is None
    )
    assert (
        renew_claim(
            engine_db, Instance.heartbeat_at, row_id, renewed, timedelta(minutes=1)
        )
        is not None
    )


def test_claim_due_skips_leased_rows(engine_db) -> None:
    ids = _seed(engine_db, due=False)
    assert (
        claim_due(
            engine_db, Instance.heartbeat_at, Instance.id.in_(ids), timedelta(minutes=5)
        )
        == []
    )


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


def test_claim_due_from_two_sessions_is_disjoint(engine_db) -> None:
    if engine_db.get_bind().dialect.name != "postgresql":
        pytest.skip("concurrent writers need postgres")
    ids = _seed(engine_db)
    where = Instance.id.in_(ids)
    with new_session() as a, new_session() as b:
        got_a = claim_due(
            a, Instance.heartbeat_at, where, timedelta(minutes=5), limit=3
        )
        got_b = claim_due(
            b, Instance.heartbeat_at, where, timedelta(minutes=5), limit=3
        )
    assert len(got_a) == len(got_b) == 3
    assert not set(got_a) & set(got_b)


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
