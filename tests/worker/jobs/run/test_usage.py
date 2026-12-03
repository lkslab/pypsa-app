"""The run monitor's compute meter, samples to ledger rows, polled and final."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import (
    BackendType,
    LedgerEntry,
    Meter,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.metering import update_wallet
from pypsa_app.backend.services.metering.compute import record_run_samples
from pypsa_app.backend.services.runs.status import REASON_BUDGET
from runner.models import JobStatusResponse, UsageSample
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.settings import settings_override
from tests.support.timing import FakeClock, fast_timing
from tests.support.users import add_user
from tests.worker.jobs.run.helpers import (
    _backend,
    _execute,
    _make_clone_dir,
    _project,
    _queued_run,
    _RouteCancelsAfterFirstTick,
)

if TYPE_CHECKING:
    import pytest
    from sqlalchemy.orm import Session

RUNNING = JobStatusResponse(job_id="x", state="running")
EXITED = JobStatusResponse(job_id="x", state="exited", exit_code=0)


def _sample(seconds: float, job_id: str = "j1") -> UsageSample:
    return UsageSample(
        job_id=job_id, unit="core_second", quantity=seconds, watermark=seconds
    )


def _rows(db: Session) -> list[LedgerEntry]:
    db.expire_all()
    return list(db.scalars(select(LedgerEntry).order_by(LedgerEntry.created_at)))


def _run(db: Session, *, backend_type: BackendType = BackendType.SLURM_SSH) -> Run:
    project = _project(db)
    _make_clone_dir(project)
    backend = _backend(db)
    backend.type = backend_type
    user = add_user(db)
    run = _queued_run(db, project, backend, user_id=user.id)
    db.commit()
    return run


async def test_samples_become_priced_rows_for_the_dispatcher(db: Session) -> None:
    settings_override(
        billing_backend_core_hour_rates={}, billing_exec_cpu_hour_rate=0.0
    )
    run = _run(db)
    settings_override(billing_backend_core_hour_rates={run.backend.name: 3.6})
    fake = FakeComputeBackend(
        [RUNNING, RUNNING, EXITED],
        usage_samples=[[_sample(10)], [_sample(25)], [_sample(40)]],
    )
    install_fake_backend(fake)

    await _execute(run)

    rows = _rows(db)
    assert sum(r.quantity for r in rows) == Decimal(40)
    for row in rows:
        assert row.user_id == run.user_id
        assert row.project_id == run.project_id
        assert (row.meter, row.resource) == (Meter.COMPUTE, run.backend.name)
        assert (row.source_kind, row.source_id) == ("run", str(run.id))
        assert row.source_part == "j1"
        assert row.unit_price == Decimal(1000)
    assert sum(r.amount for r in rows) == -40_000


async def test_the_local_backend_writes_exec_rows(db: Session) -> None:
    settings_override(billing_exec_cpu_hour_rate=3.6)
    run = _run(db, backend_type=BackendType.LOCAL)

    with new_session() as session:
        row = session.get(Run, run.id)
        assert record_run_samples(session, row, [_sample(5)]) == 1
        session.commit()

    (entry,) = _rows(db)
    assert (entry.meter, entry.resource) == (Meter.EXEC, "run")
    assert entry.unit_price == Decimal(1000)


async def test_repeated_samples_write_nothing(db: Session) -> None:
    run = _run(db)

    with new_session() as session:
        row = session.get(Run, run.id)
        assert record_run_samples(session, row, [_sample(10)]) == 1
        session.commit()
        assert record_run_samples(session, row, [_sample(10)]) == 0
        session.commit()

    assert len(_rows(db)) == 1


async def test_a_run_without_a_user_writes_no_rows(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    run = _run(db)
    run.user_id = None
    db.commit()

    with new_session() as session:
        row = session.get(Run, run.id)
        assert record_run_samples(session, row, [_sample(10)]) == 0

    assert "no user" in caplog.text
    assert _rows(db) == []


async def test_a_run_with_cache_hit_jobs_writes_what_the_backend_reports(
    db: Session,
) -> None:
    run = _run(db)
    fake = FakeComputeBackend(
        [EXITED], usage_samples=[[_sample(30, "hit"), _sample(12, "cached")]]
    )
    install_fake_backend(fake)

    await _execute(run)

    rows = _rows(db)
    assert {(r.source_part, r.quantity) for r in rows} == {
        ("hit", Decimal(30)),
        ("cached", Decimal(12)),
    }


async def test_the_final_sample_is_taken_before_finalize(db: Session) -> None:
    run = _run(db)
    fake = FakeComputeBackend([EXITED], usage_samples=[[_sample(7)]])
    at_collect: list[list[str]] = []
    fake.on_collect = lambda: at_collect.append(list(fake.events))
    install_fake_backend(fake)

    await _execute(run)

    assert fake.usage_calls[-1][2] is True
    assert at_collect == [["usage", "usage-final"]]


async def test_the_final_sample_is_taken_on_cancel(db: Session) -> None:
    run = _run(db)
    fake = _RouteCancelsAfterFirstTick([RUNNING, EXITED], run.id)
    fake.usage_samples = [[_sample(9)]]
    install_fake_backend(fake)

    await _execute(run)

    assert any(call[2] for call in fake.usage_calls)
    assert sum(r.quantity for r in _rows(db)) == Decimal(9)


async def test_usage_is_polled_at_most_every_interval(db: Session) -> None:
    run = _run(db, backend_type=BackendType.LOCAL)
    clock = FakeClock()
    fake = FakeComputeBackend(
        [RUNNING, RUNNING, RUNNING, RUNNING, EXITED], usage_samples=[[_sample(1)]]
    )
    install_fake_backend(fake)

    await _execute(
        run,
        fast_timing(clock, monitor_interval=10.0, usage_interval=25.0),
    )

    polls = [call for call in fake.usage_calls if not call[2]]
    assert len(polls) == 2


async def test_a_usage_error_leaves_the_run_succeeding(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    run = _run(db)
    fake = FakeComputeBackend(
        [RUNNING, EXITED],
        usage_samples=[UnavailableError("sacct down")],
    )
    install_fake_backend(fake)

    await _execute(run)

    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED
    assert "usage" in caplog.text
    assert _rows(db) == []


def _overdraw_setup(db: Session, *, hard: bool) -> tuple[Run, Run, FakeComputeBackend]:
    """A running and a queued run of one user whose first sample overdraws."""
    settings_override(
        mode="server",
        billing_enabled=True,
        billing_default_monthly_credit=None,
        billing_backend_core_hour_rates={},
    )
    run = _run(db)
    settings_override(billing_backend_core_hour_rates={run.backend.name: 3.6})
    update_wallet(db, run.user_id, {"hard_limit": hard})
    sibling = _queued_run(db, _project(db), run.backend, user_id=run.user_id)
    fake = FakeComputeBackend(
        [RUNNING, RUNNING, RUNNING, EXITED], usage_samples=[[_sample(10)]]
    )
    install_fake_backend(fake)
    return run, sibling, fake


async def test_a_hard_wallet_overdrawn_by_a_sample_cancels_the_users_runs(
    db: Session,
) -> None:
    run, sibling, _ = _overdraw_setup(db, hard=True)

    await _execute(run)

    db.expire_all()
    for row in (db.get(Run, run.id), db.get(Run, sibling.id)):
        assert row.status is RunStatus.CANCELLED
        assert row.status_reason == REASON_BUDGET


async def test_a_budget_cancel_stops_the_backend_job_of_a_settled_run(
    db: Session,
) -> None:
    run, sibling, fake = _overdraw_setup(db, hard=True)

    await _execute(run)

    assert str(sibling.id) in fake.cancelled


async def test_a_soft_wallet_overdrawn_keeps_running(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    run, sibling, _ = _overdraw_setup(db, hard=False)

    await _execute(run)

    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED
    assert db.get(Run, sibling.id).status is RunStatus.QUEUED
    assert "soft wallet" in caplog.text


async def test_a_slurm_backend_meters_on_the_slurm_interval(db: Session) -> None:
    run = _run(db)
    clock = FakeClock()
    fake = FakeComputeBackend([RUNNING] * 4 + [EXITED], usage_samples=[[_sample(1)]])
    install_fake_backend(fake)

    await _execute(
        run,
        fast_timing(
            clock,
            monitor_interval=10.0,
            usage_interval=5.0,
            slurm_usage_interval=25.0,
        ),
    )

    assert len([call for call in fake.usage_calls if not call[2]]) == 2
