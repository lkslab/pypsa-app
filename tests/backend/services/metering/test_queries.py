"""Month, source and user queries over the ledger."""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    LedgerEntry,
    LedgerKind,
    Meter,
    Project,
)
from pypsa_app.backend.services.metering import (
    DaySpend,
    ProjectSpend,
    UserMeterSpend,
    balances,
    daily_usage,
    first_usage_month,
    message_costs,
    month_bounds,
    prices,
    project_usage,
    user_usage,
)
from tests.support.settings import settings_override
from tests.support.users import add_user
from tests.support.worlds import *  # noqa: F403

JAN = date(2026, 1, 1)
FEB = date(2026, 2, 1)


def _row(
    db: Session,
    user,
    amount: int,
    at: datetime,
    *,
    kind: LedgerKind = LedgerKind.USAGE,
    meter: Meter | None = Meter.LLM,
    source: tuple[str, str] | None = None,
    project: Project | None = None,
) -> None:
    db.add(
        LedgerEntry(
            user_id=user.id,
            project_id=project.id if project else None,
            kind=kind,
            meter=meter,
            amount=amount,
            quantity=Decimal(1),
            created_at=at.replace(tzinfo=None),
            source_kind=source[0] if source else None,
            source_id=source[1] if source else None,
        )
    )
    db.commit()


def test_month_bounds_are_naive_utc_and_roll_the_year() -> None:
    assert month_bounds(date(2026, 12, 9)) == (
        datetime(2026, 12, 1),  # noqa: DTZ001
        datetime(2027, 1, 1),  # noqa: DTZ001
    )


def test_credits_count_in_balances_but_in_no_spend_query(db: Session) -> None:
    user = add_user(db)
    at = datetime(2026, 1, 10, tzinfo=UTC)
    _row(db, user, 9_000_000, at, kind=LedgerKind.TOPUP, meter=None)
    _row(db, user, 5_000_000, at, kind=LedgerKind.GRANT, meter=None)
    _row(db, user, -2_000_000, at)
    assert balances(db) == {user.id: 12_000_000}
    assert balances(db, [user.id]) == {user.id: 12_000_000}
    assert sum(d.spend for d in daily_usage(db, JAN)) == 2_000_000
    assert [u.spend for u in user_usage(db, JAN)] == [2_000_000]
    assert [p.spend for p in project_usage(db, JAN, user_id=user.id)] == [2_000_000]


def test_the_utc_boundary_splits_the_months(db: Session) -> None:
    user = add_user(db)
    _row(db, user, -1, datetime(2026, 1, 31, 23, 59, 59, tzinfo=UTC))
    _row(db, user, -10, datetime(2026, 2, 1, 0, 0, tzinfo=UTC))
    assert daily_usage(db, JAN) == [
        DaySpend(date(2026, 1, 31), Meter.LLM, Decimal(1), 1)
    ]
    assert daily_usage(db, FEB) == [DaySpend(FEB, Meter.LLM, Decimal(1), 10)]
    assert [u.spend for u in user_usage(db, JAN)] == [1]
    assert [u.spend for u in user_usage(db, FEB)] == [10]


def test_the_daily_series_is_sparse_and_split_per_meter(db: Session) -> None:
    user, other = add_user(db), add_user(db)
    _row(db, user, -3, datetime(2026, 1, 5, 8, tzinfo=UTC))
    _row(db, user, -4, datetime(2026, 1, 5, 9, tzinfo=UTC))
    _row(db, user, -5, datetime(2026, 1, 5, 9, tzinfo=UTC), meter=Meter.COMPUTE)
    _row(db, user, -6, datetime(2026, 1, 20, tzinfo=UTC), meter=Meter.EXEC)
    _row(db, other, -100, datetime(2026, 1, 6, tzinfo=UTC))
    assert daily_usage(db, JAN, user_id=user.id) == [
        DaySpend(date(2026, 1, 5), Meter.COMPUTE, Decimal(1), 5),
        DaySpend(date(2026, 1, 5), Meter.LLM, Decimal(2), 7),
        DaySpend(date(2026, 1, 20), Meter.EXEC, Decimal(1), 6),
    ]
    assert len(daily_usage(db, JAN)) == 4


def test_message_costs_map_to_uuid_keys(db: Session) -> None:
    user = add_user(db)
    at = datetime(2026, 1, 5, tzinfo=UTC)
    run, bare, msg = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    _row(db, user, -3, at, source=("run", str(run)))
    _row(db, user, -4, at, source=("run", str(run)))
    _row(db, user, -9, at, source=("message", str(msg)))
    assert message_costs(db, [msg, bare]) == {msg: 9}


def _session(db: Session, user, project: Project | None = None):
    if project is None:
        project = Project(name="p")
        db.add(project)
        db.flush()
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.flush()
    messages = [
        AgentMessage(session_id=session.id, role="assistant", active=i == 0)
        for i in range(2)
    ]
    db.add_all(messages)
    db.commit()
    return session, messages


def test_project_usage_counts_distinct_runs_and_sessions(db: Session) -> None:
    user = add_user(db)
    project = Project(name="p")
    db.add(project)
    db.commit()
    at = datetime(2026, 1, 5, tzinfo=UTC)
    _, (first, second) = _session(db, user, project)
    runs = [str(uuid.uuid4()), str(uuid.uuid4())]
    for run in runs:
        _row(db, user, -10, at, project=project, source=("run", run))
        _row(db, user, -10, at, project=project, source=("run", run))
    _row(db, user, -5, at, project=project, source=("message", str(first.id)))
    _row(db, user, -5, at, project=project, source=("message", str(second.id)))
    _row(db, user, -1, at)
    assert project_usage(db, JAN, user_id=user.id) == [
        ProjectSpend(project.id, 50, 2, 1),
        ProjectSpend(None, 1, 0, 0),
    ]
    assert project_usage(db, FEB, user_id=user.id) == []


def test_user_usage_is_one_row_per_user_and_meter(db: Session) -> None:
    a, b = add_user(db), add_user(db)
    at = datetime(2026, 1, 5, tzinfo=UTC)
    _row(db, a, -1, at)
    _row(db, a, -2, at)
    _row(db, a, -4, at, meter=Meter.EXEC)
    _row(db, b, -8, at)
    rows = user_usage(db, JAN)
    assert sorted((r.user_id, r.meter, r.spend) for r in rows) == sorted(
        [(a.id, Meter.LLM, 3), (a.id, Meter.EXEC, 4), (b.id, Meter.LLM, 8)]
    )
    assert all(isinstance(r, UserMeterSpend) for r in rows)


def test_first_usage_month_ignores_older_credits(db: Session) -> None:
    user = add_user(db)
    other = add_user(db)
    assert first_usage_month(db) is None
    _row(
        db,
        user,
        5,
        datetime(2025, 11, 2, tzinfo=UTC),
        kind=LedgerKind.TOPUP,
        meter=None,
    )
    _row(db, user, -1, datetime(2026, 1, 20, tzinfo=UTC))
    _row(db, other, -1, datetime(2025, 12, 3, tzinfo=UTC))
    assert first_usage_month(db) == date(2025, 12, 1)
    assert first_usage_month(db, user_id=user.id) == JAN


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({}, False),
        ({"billing_exec_cpu_hour_rate": 0}, False),
        ({"billing_backend_core_hour_rates": {"slurm": 0}}, False),
        ({"billing_llm_prices": {"m": {"input": 1, "output": 2}}}, True),
        ({"billing_exec_cpu_hour_rate": 0.5}, True),
        ({"billing_backend_core_hour_rates": {"slurm": 0, "k8s": 0.1}}, True),
    ],
)
def test_any_priced(overrides: dict, *, expected: bool) -> None:
    settings_override(mode="server", **overrides)
    assert prices.any_priced() is expected
