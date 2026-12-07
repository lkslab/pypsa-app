"""Unit tests for the periodic tick, which reaps, sweeps and evaluates monitors.

``tick_once`` runs its phases each isolated in its own try/except.
``sweep_stuck_runs`` itself is covered by ``test_run_reconcile.py``.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import (
    AgentMonitor,
    AgentSession,
    BackendType,
    ComputeBackendRow,
    LedgerEntry,
    MonitorKind,
    MonitorState,
    Run,
    RunStatus,
    User,
    UserRole,
    UserStatus,
    utcnow,
)
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.agent.session_log import MemorySessionLog
from pypsa_app.backend.services.metering import update_wallet
from pypsa_app.backend.services.runs import reconcile
from pypsa_app.backend.services.runs.backend_sync import LOCAL_BACKEND_NAME
from pypsa_app.worker import tick
from tests.support.agent import capture_opened_turns
from tests.support.jobs import drain_jobs
from tests.support.settings import settings_override
from tests.support.users import add_project
from tests.support.worker import IdleWorker

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.runs.callback import PendingCallback


def add_user(db: Session) -> User:
    user = User(
        username=f"u-{uuid.uuid4().hex[:8]}",
        role=UserRole.MEMBER,
        status=UserStatus.ACTIVE,
    )
    db.add(user)
    db.commit()
    return user


async def _ticks(
    n: int = 1,
    *,
    health: tick.TickHealth | None = None,
    reconcile: bool = True,
    phases: tick.TickPhases = tick.REAL_PHASES,
) -> None:
    """Run ``n`` ticks, then await the fire-and-forget tasks they scheduled."""
    health = health if health is not None else tick.TickHealth()
    tasks: set[asyncio.Task[Any]] = set()

    def _track(task: asyncio.Task[Any]) -> None:
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    for _ in range(n):
        await tick.tick_once(
            health,
            _track,
            log=MemorySessionLog(),
            reconcile=reconcile,
            phases=phases,
        )
    await asyncio.gather(*tasks, return_exceptions=True)


# --- phase ordering and isolation --------------------------------------------


async def test_tick_runs_phases_in_order(db: Session) -> None:
    calls: list[str] = []

    async def _sweep() -> list[PendingCallback]:
        calls.append("sweep")
        return []

    def _evaluate() -> set[uuid.UUID]:
        calls.append("evaluate")
        return set()

    phases = replace(
        tick.REAL_PHASES,
        reap=lambda: calls.append("reap"),
        sweep_stuck_runs=_sweep,
        evaluate_armed=_evaluate,
    )

    await _ticks(phases=phases)

    assert calls == ["reap", "sweep", "evaluate"]


async def test_failed_reap_counts_once_and_later_phases_still_run(db: Session) -> None:
    calls: list[str] = []

    def _reap() -> None:
        msg = "boom-reap"
        raise RuntimeError(msg)

    async def _reconcile() -> list[PendingCallback]:
        calls.append("sweep")
        return []

    phases = replace(tick.REAL_PHASES, reap=_reap, sweep_stuck_runs=_reconcile)
    health = tick.TickHealth()

    await _ticks(health=health, phases=phases)

    assert calls == ["sweep"]
    assert health.consecutive_failures == 1


async def test_tick_without_runs_still_evaluates_monitors(db: Session) -> None:
    calls: list[str] = []

    async def _reconcile() -> list[PendingCallback]:
        calls.append("sweep")
        return []

    def _evaluate() -> set[uuid.UUID]:
        calls.append("evaluate")
        return set()

    phases = replace(
        tick.REAL_PHASES, sweep_stuck_runs=_reconcile, evaluate_armed=_evaluate
    )

    await _ticks(reconcile=False, phases=phases)

    assert calls == ["evaluate"]


async def test_tick_reconcile_failure_does_not_skip_monitor_evaluation(
    db: Session,
) -> None:
    calls: list[str] = []

    async def _reconcile() -> list[PendingCallback]:
        msg = "boom"
        raise RuntimeError(msg)

    def _evaluate() -> set[uuid.UUID]:
        calls.append("evaluate")
        return set()

    phases = replace(
        tick.REAL_PHASES, sweep_stuck_runs=_reconcile, evaluate_armed=_evaluate
    )

    await _ticks(phases=phases)

    assert calls == ["evaluate"]


async def test_tick_evaluate_failure_counts_once_after_the_earlier_phases_ran(
    db: Session,
) -> None:
    """``evaluate_armed`` raising is the last phase's failure, one count."""
    calls: list[str] = []

    async def _reconcile() -> list[PendingCallback]:
        calls.append("sweep")
        return []

    def _evaluate() -> set[uuid.UUID]:
        msg = "boom"
        raise RuntimeError(msg)

    phases = replace(
        tick.REAL_PHASES,
        reap=lambda: calls.append("reap"),
        sweep_stuck_runs=_reconcile,
        evaluate_armed=_evaluate,
    )
    health = tick.TickHealth()

    await _ticks(health=health, phases=phases)

    assert calls == ["reap", "sweep"]
    assert health.consecutive_failures == 1


# --- failure escalation -------------------------------------------------
#
# Each test drives tick_once directly with stub phases.


async def _always_fails() -> list[PendingCallback]:
    msg = "boom"
    raise RuntimeError(msg)


async def test_tick_multiple_failed_phases_increment_health_once(db: Session) -> None:
    """Both phase 1 and phase 2 failing in the same tick still counts as
    exactly one failure against the health counter."""

    async def _reconcile() -> list[PendingCallback]:
        msg = "boom-reconcile"
        raise RuntimeError(msg)

    def _evaluate() -> set[uuid.UUID]:
        msg = "boom-evaluate"
        raise RuntimeError(msg)

    phases = replace(
        tick.REAL_PHASES, sweep_stuck_runs=_reconcile, evaluate_armed=_evaluate
    )
    health = tick.TickHealth()

    await _ticks(health=health, phases=phases)

    assert health.consecutive_failures == 1
    assert health.total_failures == 1


async def test_tick_logs_warning_below_escalation_threshold(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    below_threshold = tick._ESCALATION_THRESHOLD - 1
    phases = replace(tick.REAL_PHASES, sweep_stuck_runs=_always_fails)
    health = tick.TickHealth()

    with caplog.at_level(logging.WARNING, logger=tick.__name__):
        await _ticks(below_threshold, health=health, phases=phases)

    assert health.consecutive_failures == below_threshold
    assert health.total_failures == below_threshold
    assert health.escalated is False
    assert health.last_failure_at is not None
    records = [r for r in caplog.records if r.name == tick.__name__]
    assert len(records) == below_threshold
    assert all(r.levelno == logging.WARNING for r in records)


async def test_tick_escalates_at_threshold(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    threshold = tick._ESCALATION_THRESHOLD
    phases = replace(tick.REAL_PHASES, sweep_stuck_runs=_always_fails)
    health = tick.TickHealth()

    with caplog.at_level(logging.WARNING, logger=tick.__name__):
        await _ticks(threshold, health=health, phases=phases)

    assert health.consecutive_failures == threshold
    assert health.escalated is True
    records = [r for r in caplog.records if r.name == tick.__name__]
    error_records = [r for r in records if r.levelno == logging.ERROR]
    warning_records = [r for r in records if r.levelno == logging.WARNING]
    assert len(records) == threshold  # exactly one health log line per tick
    assert len(error_records) == 1
    assert str(threshold) in error_records[0].getMessage()
    assert len(warning_records) == threshold - 1


async def test_tick_recovers_after_failures_resets_counter(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    failures_before_recovery = 3
    calls = 0

    async def _fails_then_recovers() -> list[PendingCallback]:
        nonlocal calls
        calls += 1
        if calls <= failures_before_recovery:
            msg = "boom"
            raise RuntimeError(msg)
        return []

    phases = replace(tick.REAL_PHASES, sweep_stuck_runs=_fails_then_recovers)
    health = tick.TickHealth()

    with caplog.at_level(logging.INFO, logger=tick.__name__):
        await _ticks(failures_before_recovery + 1, health=health, phases=phases)

    assert health.consecutive_failures == 0
    assert health.total_failures == failures_before_recovery
    assert health.passes == 1
    records = [r for r in caplog.records if r.name == tick.__name__]
    info_records = [r for r in records if r.levelno == logging.INFO]
    assert len(info_records) == 1
    assert str(failures_before_recovery) in info_records[0].getMessage()


# --- end-to-end: reconcile + monitor delivery --------------------------------


async def test_tick_settles_and_delivers_a_run_monitor(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tick that settles a linked run also evaluates its monitor, fires it and
    enqueues the delivery, which a drain then carries into the session.
    """
    user = add_user(db)
    project = add_project(db, user, name="p")

    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()

    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
        started_at=utcnow() - timedelta(hours=2),
    )
    db.add(run)
    db.commit()
    settings_override(mode="server", run_max_duration=60)

    async def _stop(_run_id: uuid.UUID) -> None:
        return None

    monkeypatch.setattr(reconcile, "stop_job", _stop)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )

    turn_calls = capture_opened_turns(monkeypatch)

    await _ticks()
    assert drain_jobs(kinds=("delivery",)) == 1

    assert len(turn_calls) == 1
    assert turn_calls[0].session_id == session.id
    with new_session() as fresh:
        fresh_monitor = fresh.get(AgentMonitor, monitor.id)
        assert fresh_monitor.state == MonitorState.FIRED
        assert fresh_monitor.delivered_message_id is not None
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.FAILED
        assert monitors_module.active_monitors(fresh, [session.id]) == {}


# --- lifespan wiring ---------------------------------------------------------


class TestLifespanInLocalMode:
    """create_app boots in local mode; server mode needs valkey for its rate limits."""

    @pytest.fixture
    def settings_overrides(self) -> dict[str, object]:
        return {"mode": "local"}

    def test_lifespan_runs_the_worker_and_exposes_its_state(
        self, engine_db: Session
    ) -> None:
        """create_app's lifespan runs the in-process worker as a task, stops it on
        shutdown, and syncs the configured backends into the DB.
        """

        real_app = create_app(worker_factory=IdleWorker)
        with TestClient(real_app):
            running = real_app.state.worker_task
            assert running is not None
            assert not running.done()

        assert running.done()
        assert real_app.state.worker_task is None
        assert isinstance(real_app.state.worker.tick_health, tick.TickHealth)
        assert isinstance(real_app.state.session_log, MemorySessionLog)
        assert [probe.name for probe in real_app.state.health_probes] == [
            "database",
            "cache",
            "worker",
            "exec_host",
            "local_executor",
            "reconcile",
        ]

        with new_session() as fresh:
            local_row = fresh.scalar(
                select(ComputeBackendRow).where(
                    ComputeBackendRow.name == LOCAL_BACKEND_NAME
                )
            )
        assert local_row is not None
        assert local_row.is_active is True
        assert local_row.type == BackendType.LOCAL


# --- ReconcileProbe ----------------------------------------------------------


async def test_reconcile_probe_turns_unhealthy_after_three_consecutive_failures() -> (
    None
):
    health = tick.TickHealth()
    probe = tick.ReconcileProbe(lambda: health)

    assert probe.name == "reconcile"
    assert await probe.check() == {
        "status": "healthy",
        "detail": "passes=0 failures=0 consecutive=0",
    }

    health.consecutive_failures = health.total_failures = 2
    assert (await probe.check())["status"] == "healthy"

    health.consecutive_failures = health.total_failures = 3
    assert await probe.check() == {
        "status": "unhealthy",
        "detail": "passes=0 failures=3 consecutive=3",
    }

    health.consecutive_failures = 0
    health.passes = 1
    assert await probe.check() == {
        "status": "healthy",
        "detail": "passes=1 failures=3 consecutive=0",
    }


async def test_reconcile_probe_is_unhealthy_before_the_worker_exists() -> None:
    probe = tick.ReconcileProbe(lambda: None)

    assert await probe.check() == {
        "status": "unhealthy",
        "detail": "worker not started",
    }


async def test_the_tick_passes_the_log_to_the_evaluate_phase(db: Session) -> None:
    session_id = uuid.uuid4()
    seen: list[tuple[object, uuid.UUID]] = []

    async def _announce(log: object, sid: uuid.UUID) -> None:
        seen.append((log, sid))

    phases = replace(
        tick.REAL_PHASES,
        evaluate_armed=lambda: {session_id},
        announce_monitors=_announce,
    )
    log = MemorySessionLog()

    await tick.tick_once(
        tick.TickHealth(),
        lambda _task: None,
        log=log,
        reconcile=False,
        phases=phases,
    )

    assert seen == [(log, session_id)]


# --- wallet top-up phase ------------------------------------------------------


async def test_tick_runs_the_top_up_phase_last(db: Session) -> None:
    calls: list[str] = []
    phases = replace(
        tick.REAL_PHASES,
        reap=lambda: calls.append("reap"),
        top_up_wallets=lambda: calls.append("top_up"),
    )

    await _ticks(phases=phases)

    assert calls[0] == "reap"
    assert calls[-1] == "top_up"


async def test_failed_top_up_counts_once_and_the_other_phases_still_run(
    db: Session,
) -> None:
    calls: list[str] = []

    def _top_up() -> None:
        msg = "boom-top-up"
        raise RuntimeError(msg)

    phases = replace(
        tick.REAL_PHASES,
        reap=lambda: calls.append("reap"),
        top_up_wallets=_top_up,
        evaluate_armed=lambda: calls.append("evaluate") or set(),
    )
    health = tick.TickHealth()

    await _ticks(health=health, phases=phases)

    assert calls == ["reap", "evaluate"]
    assert health.consecutive_failures == 1


def _wallet_due(db: Session, *, billing: bool) -> None:
    """A wallet with a credit whose month has never been topped up."""
    settings_override(mode="server", billing_enabled=billing)
    user = add_user(db)
    update_wallet(db, user.id, {"monthly_credit": 5_000_000})


def _ledger_rows(db: Session) -> int:
    db.expire_all()
    return db.scalar(select(func.count()).select_from(LedgerEntry)) or 0


def test_real_top_up_is_inert_with_billing_off(db: Session) -> None:
    _wallet_due(db, billing=False)

    tick.top_up_wallets()

    assert _ledger_rows(db) == 0


def test_real_top_up_writes_the_month_when_billing_is_on(db: Session) -> None:
    _wallet_due(db, billing=True)

    tick.top_up_wallets()

    assert _ledger_rows(db) == 1
