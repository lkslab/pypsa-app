"""The usage ledger, append-only rows, idempotent samples, balance and usage queries."""

from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import LedgerEntry, LedgerKind, Meter, utcnow
from pypsa_app.backend.services.metering import (
    balance,
    record_sample,
    record_usage,
    usage,
)
from tests.support.users import add_project, add_user
from tests.support.worlds import *  # noqa: F403


def _usage(db: Session, user, project=None, **kw):
    args = {
        "user_id": user.id,
        "project_id": project.id if project else None,
        "meter": Meter.LLM,
        "resource": "m1",
        "unit": "token",
        "quantity": Decimal(1000),
        "unit_price": Decimal("2.5"),
        "source_kind": "message",
        "source_id": "m",
    }
    row = record_usage(db, **(args | kw))
    db.commit()
    return row


def test_usage_row_round_trips_with_amount(db: Session) -> None:
    user = add_user(db)
    row = _usage(db, user, detail={"input": 1})
    got = db.scalars(select(LedgerEntry)).one()
    assert got.id == row.id
    assert got.kind == LedgerKind.USAGE
    assert got.amount == -2500
    assert got.quantity == Decimal(1000)
    assert got.detail == {"input": 1}
    assert got.created_at is not None


def test_zero_price_writes_the_row(db: Session) -> None:
    row = _usage(db, add_user(db), unit_price=Decimal(0))
    assert row is not None
    assert row.amount == 0


def test_zero_quantity_writes_nothing(db: Session) -> None:
    assert _usage(db, add_user(db), quantity=Decimal(0)) is None
    assert db.scalars(select(LedgerEntry)).all() == []


def _sample(db: Session, user, quantity, watermark):
    row = record_sample(
        db,
        user_id=user.id,
        project_id=None,
        meter=Meter.COMPUTE,
        resource="slurm",
        unit="core_second",
        unit_price=Decimal(2),
        source_kind="run",
        source_id="r1",
        source_part="job1",
        quantity=Decimal(quantity),
        watermark=Decimal(watermark),
    )
    db.commit()
    return row


def test_samples_write_deltas_above_the_watermark(db: Session) -> None:
    user = add_user(db)
    first = _sample(db, user, 100, 10)
    assert _sample(db, user, 100, 10) is None
    third = _sample(db, user, 250, 25)
    assert first.quantity == 100
    assert third.quantity == 150
    rows = db.scalars(select(LedgerEntry)).all()
    assert len(rows) == 2
    assert sum(r.quantity for r in rows) == 250
    assert third.amount == -300
    assert _sample(db, user, 300, 20) is None


def test_balance_sums_grants_and_usage(db: Session) -> None:
    user = add_user(db)
    other = add_user(db)
    db.add(LedgerEntry(user_id=user.id, kind=LedgerKind.GRANT, amount=10_000))
    db.add(LedgerEntry(user_id=other.id, kind=LedgerKind.GRANT, amount=7))
    db.commit()
    _usage(db, user)
    assert balance(db, user.id) == 7_500
    assert balance(db, add_user(db).id) == 0


def test_usage_filters_by_user_project_meter_and_window(db: Session) -> None:
    a, b = add_user(db), add_user(db)
    project = add_project(db, a)
    old = _usage(db, a, project)
    old.created_at = utcnow() - timedelta(days=10)
    _usage(db, a, project)
    _usage(db, a, None, meter=Meter.EXEC, resource="run", unit="core_second")
    _usage(db, b, None)
    db.add(LedgerEntry(user_id=a.id, kind=LedgerKind.GRANT, amount=5))
    db.commit()

    assert sum(t.amount for t in usage(db)) == -4 * 2500
    assert [t.quantity for t in usage(db, user_id=b.id)] == [Decimal(1000)]
    by_project = usage(db, project_id=project.id)
    assert len(by_project) == 1
    assert by_project[0].quantity == 2000
    assert by_project[0].amount == -5000
    assert [t.meter for t in usage(db, user_id=a.id, meter=Meter.EXEC)] == [Meter.EXEC]
    now = utcnow()
    recent = usage(db, project_id=project.id, since=now - timedelta(days=1))
    assert recent[0].quantity == 1000
    assert usage(db, project_id=project.id, until=old.created_at) == []
    assert usage(db, project_id=project.id, since=old.created_at)[0].quantity == 2000
