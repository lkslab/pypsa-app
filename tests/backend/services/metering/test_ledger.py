"""The usage ledger, append-only rows, idempotent samples, balance and usage queries."""

import uuid
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    LedgerEntry,
    LedgerKind,
    Meter,
    utcnow,
)
from pypsa_app.backend.services.metering import (
    balance,
    record_sample,
    record_usage,
    run_cost,
    run_costs,
    session_cost,
    usage,
)
from pypsa_app.backend.settings import current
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


def _session_with_messages(db: Session, user, n: int):
    project = add_project(db, user)
    session = AgentSession(user_id=user.id, name="s", project_id=project.id)
    db.add(session)
    db.flush()
    messages = [
        AgentMessage(session_id=session.id, role="assistant", parts={})
        for _ in range(n)
    ]
    db.add_all(messages)
    db.commit()
    return session, messages


def test_session_cost_sums_its_messages_only(db: Session) -> None:
    user = add_user(db)
    session, (m1, m2) = _session_with_messages(db, user, 2)
    _, (other,) = _session_with_messages(db, user, 1)
    _usage(db, user, source_id=str(m1.id))
    _usage(db, user, source_id=str(m2.id), resource="m2")
    _usage(db, user, source_id=str(other.id))
    cost = session_cost(db, session.id)
    assert cost.amount == 5000
    assert cost.currency == current().billing_currency
    assert cost.unpriced == []


def test_session_cost_lists_zero_priced_models(db: Session) -> None:
    user = add_user(db)
    session, (m1,) = _session_with_messages(db, user, 1)
    _usage(db, user, source_id=str(m1.id), resource="free-b", unit_price=Decimal(0))
    _usage(db, user, source_id=str(m1.id), resource="free-a", unit_price=Decimal(0))
    _usage(db, user, source_id=str(m1.id))
    assert session_cost(db, session.id).unpriced == ["free-a", "free-b"]


def test_session_cost_ignores_exec_rows_and_their_zero_price(db: Session) -> None:
    user = add_user(db)
    session, (m1,) = _session_with_messages(db, user, 1)
    _usage(
        db,
        user,
        meter=Meter.EXEC,
        resource="exec-host",
        unit="second",
        unit_price=Decimal(0),
        source_id=str(m1.id),
    )
    cost = session_cost(db, session.id)
    assert cost.amount == 0
    assert cost.unpriced == []


def _run_row(db: Session, user, run_id: str, **kw):
    args = {
        "meter": Meter.COMPUTE,
        "resource": "slurm",
        "unit": "core_second",
        "quantity": Decimal(100),
        "unit_price": Decimal(2),
        "source_kind": "run",
        "source_id": run_id,
    }
    return _usage(db, user, **(args | kw))


def test_run_cost_sums_compute_and_exec_rows(db: Session) -> None:
    user = add_user(db)
    _run_row(db, user, "r1")
    _run_row(db, user, "r1", meter=Meter.EXEC, resource="exec-host")
    _run_row(db, user, "r2")
    _usage(db, user, source_id="r1")
    cost = run_cost(db, "r1")
    assert cost.amount == 400
    assert cost.currency == current().billing_currency
    assert cost.unpriced == []


def test_run_cost_lists_a_zero_rate_backend_not_a_zero_exec_host(db: Session) -> None:
    user = add_user(db)
    _run_row(db, user, "r1", resource="slurm", unit_price=Decimal(0))
    _run_row(
        db, user, "r1", meter=Meter.EXEC, resource="exec-host", unit_price=Decimal(0)
    )
    assert run_cost(db, "r1").unpriced == ["slurm"]


def test_run_costs_matches_run_cost_for_each_run(db: Session) -> None:
    user = add_user(db)
    a, b, bare = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    _run_row(db, user, str(a), resource="slurm", unit_price=Decimal(0))
    _run_row(db, user, str(a), meter=Meter.EXEC, resource="exec-host")
    _run_row(db, user, str(b))
    costs = run_costs(db, [a, b, bare])
    assert costs == {i: run_cost(db, i) for i in (a, b, bare)}
    assert costs[bare].amount == 0
    assert costs[a].unpriced == ["slurm"]


def test_cost_without_rows_is_zero(db: Session) -> None:
    session, _ = _session_with_messages(db, add_user(db), 1)
    for cost in (session_cost(db, session.id), run_cost(db, "none")):
        assert cost.amount == 0
        assert cost.unpriced == []
