"""Unit tests for the periodic tick: reconcile, evaluate monitors, resume.

``run_tick_loop`` wraps ``reconcile_runs`` plus the agent monitor-evaluation
and resume-delivery sweep, three phases each isolated in its own try/except
(the monitor phase in two). Driven directly rather than through the real
``while True`` by making its ``asyncio.sleep`` raise after a fixed number of
iterations. The pure ``reconcile_runs`` behavior itself is covered by
``test_run_reconcile.py``; this file only covers the loop around it.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from prefect import flow
from prefect.client.orchestration import get_client
from prefect.client.schemas.objects import StateType
from prefect.states import State
from sqlalchemy import select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import (
    AgentMonitor,
    AgentSession,
    ComputeBackendRow,
    MonitorKind,
    MonitorState,
    Project,
    Run,
    RunStatus,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.agent.monitors import Delivery
from pypsa_app.backend.services.agent.turn_log import MemoryTurnLog, TurnLog
from pypsa_app.backend.services.runs.backend_registry import (
    LOCAL_BACKEND_NAME,
    BackendRegistry,
)
from pypsa_app.backend.tasks import tick
from pypsa_app.backend.tasks.serving import LocalPrefect
from tests.helpers.agent import capture_turn_specs
from tests.helpers.flows import new_flow_run

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.runs.callback import PendingCallback

pytestmark = pytest.mark.prefect


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


@flow(name="test-tick-noop")
def _noop_flow() -> None:
    """Never actually run; only its flow-run id and state matter here."""


def _new_flow_run() -> uuid.UUID:
    """Register a fresh flow run, so its id can be a Run's id."""
    return new_flow_run(_noop_flow).id


async def _set_state(flow_run_id: uuid.UUID, state_type: StateType) -> None:
    """Force a flow run straight to ``state_type``, bypassing orchestration."""
    async with get_client() as client:
        await client.set_flow_run_state(flow_run_id, State(type=state_type), force=True)


def add_user(db: Session) -> User:
    user = User(
        username=f"u-{uuid.uuid4().hex[:8]}",
        role=UserRole.MEMBER,
        status=UserStatus.ACTIVE,
    )
    db.add(user)
    db.commit()
    return user


def _sleep_after(n: int):
    """Real ``asyncio.sleep(0)`` for ``n`` calls, then stop the loop."""
    calls = 0
    real_sleep = asyncio.sleep

    async def _fake(_interval: float) -> None:
        nonlocal calls
        calls += 1
        if calls > n:
            raise asyncio.CancelledError
        await real_sleep(0)

    return _fake


# --- jitter -------------------------------------------------------------------


async def test_tick_sleeps_are_jittered_within_bounds(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []
    real_sleep = asyncio.sleep

    async def _record(delay: float) -> None:
        sleeps.append(delay)
        if len(sleeps) > 50:
            raise asyncio.CancelledError
        await real_sleep(0)

    monkeypatch.setattr(tick, "reap", lambda: None)
    monkeypatch.setattr(tick.asyncio, "sleep", _record)

    with pytest.raises(asyncio.CancelledError):
        await tick.run_tick_loop(
            interval=10, health=tick.TickHealth(), log=MemoryTurnLog(), reconcile=False
        )

    assert all(8.0 <= delay <= 12.0 for delay in sleeps)
    assert len(set(sleeps)) > 1


# --- phase ordering and isolation --------------------------------------------


async def test_tick_runs_phases_in_order(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    async def _reconcile() -> list[PendingCallback]:
        calls.append("reconcile")
        return []

    async def _sweep() -> list[PendingCallback]:
        calls.append("sweep")
        return []

    async def _evaluate() -> None:
        calls.append("evaluate")

    def _claim() -> list[Delivery]:
        calls.append("claim")
        return []

    monkeypatch.setattr(tick, "reap", lambda: calls.append("reap"))
    monkeypatch.setattr(tick, "reconcile_runs", _reconcile)
    monkeypatch.setattr(tick, "sweep_stuck_runs", _sweep)
    monkeypatch.setattr(tick, "evaluate_monitors", _evaluate)
    monkeypatch.setattr(tick, "claim_deliveries", _claim)
    monkeypatch.setattr(tick.asyncio, "sleep", _sleep_after(1))

    with pytest.raises(asyncio.CancelledError):
        await tick.run_tick_loop(
            interval=0, health=tick.TickHealth(), log=MemoryTurnLog()
        )

    assert calls == ["reap", "reconcile", "sweep", "evaluate", "claim"]


async def test_failed_reap_counts_once_and_later_phases_still_run(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def _reap() -> None:
        msg = "boom-reap"
        raise RuntimeError(msg)

    async def _reconcile() -> list[PendingCallback]:
        calls.append("reconcile")
        return []

    monkeypatch.setattr(tick, "reap", _reap)
    monkeypatch.setattr(tick, "reconcile_runs", _reconcile)
    monkeypatch.setattr(tick.asyncio, "sleep", _sleep_after(1))
    health = tick.TickHealth()

    with pytest.raises(asyncio.CancelledError):
        await tick.run_tick_loop(interval=0, health=health, log=MemoryTurnLog())

    assert calls == ["reconcile"]
    assert health.consecutive_failures == 1


async def test_tick_without_runs_still_evaluates_monitors(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    async def _reconcile() -> list[PendingCallback]:
        calls.append("reconcile")
        return []

    async def _evaluate() -> None:
        calls.append("evaluate")

    def _claim() -> list[Delivery]:
        calls.append("claim")
        return []

    monkeypatch.setattr(tick, "reconcile_runs", _reconcile)
    monkeypatch.setattr(tick, "evaluate_monitors", _evaluate)
    monkeypatch.setattr(tick, "claim_deliveries", _claim)
    monkeypatch.setattr(tick.asyncio, "sleep", _sleep_after(1))

    with pytest.raises(asyncio.CancelledError):
        await tick.run_tick_loop(
            interval=0, health=tick.TickHealth(), log=MemoryTurnLog(), reconcile=False
        )

    assert calls == ["evaluate", "claim"]


async def test_tick_reconcile_failure_does_not_skip_monitor_evaluation(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    async def _reconcile() -> list[PendingCallback]:
        msg = "boom"
        raise RuntimeError(msg)

    async def _evaluate() -> None:
        calls.append("evaluate")

    def _claim() -> list[Delivery]:
        return []

    monkeypatch.setattr(tick, "reconcile_runs", _reconcile)
    monkeypatch.setattr(tick, "evaluate_monitors", _evaluate)
    monkeypatch.setattr(tick, "claim_deliveries", _claim)
    monkeypatch.setattr(tick.asyncio, "sleep", _sleep_after(1))

    with pytest.raises(asyncio.CancelledError):
        await tick.run_tick_loop(
            interval=0, health=tick.TickHealth(), log=MemoryTurnLog()
        )

    assert calls == ["evaluate"]


async def test_tick_monitor_failure_does_not_skip_resume_delivery_for_claimed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``evaluate_monitors`` raising must not stop ``claim_deliveries`` (a
    separate try within the same phase), nor the resume-delivery phase for
    whatever it still claims."""
    delivered: list[Delivery] = []
    delivery = Delivery(session_id=uuid.uuid4(), monitor_ids=[uuid.uuid4()])

    async def _reconcile() -> list[PendingCallback]:
        return []

    async def _evaluate() -> None:
        msg = "boom"
        raise RuntimeError(msg)

    def _claim() -> list[Delivery]:
        return [delivery]

    async def _start_resume_turn(d: Delivery, _log: TurnLog) -> None:
        delivered.append(d)

    monkeypatch.setattr(tick, "reconcile_runs", _reconcile)
    monkeypatch.setattr(tick, "evaluate_monitors", _evaluate)
    monkeypatch.setattr(tick, "claim_deliveries", _claim)
    monkeypatch.setattr(tick, "start_resume_turn", _start_resume_turn)
    monkeypatch.setattr(tick.asyncio, "sleep", _sleep_after(1))

    with pytest.raises(asyncio.CancelledError):
        await tick.run_tick_loop(
            interval=0, health=tick.TickHealth(), log=MemoryTurnLog()
        )

    assert delivered == [delivery]


# --- failure escalation -------------------------------------------------
#
# TickHealth is a plain counter the loop mutates in place. Each test drives
# run_tick_loop directly with reconcile_runs (and/or evaluate_monitors)
# monkeypatched and asyncio.sleep raising CancelledError after a fixed
# number of iterations.


async def _always_fails() -> list[PendingCallback]:
    msg = "boom"
    raise RuntimeError(msg)


async def test_tick_multiple_failed_phases_increment_health_once(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both phase 1 and phase 2 failing in the same tick still counts as
    exactly one failure against the health counter."""

    async def _reconcile() -> list[PendingCallback]:
        msg = "boom-reconcile"
        raise RuntimeError(msg)

    async def _evaluate() -> None:
        msg = "boom-evaluate"
        raise RuntimeError(msg)

    monkeypatch.setattr(tick, "reconcile_runs", _reconcile)
    monkeypatch.setattr(tick, "evaluate_monitors", _evaluate)
    monkeypatch.setattr(tick.asyncio, "sleep", _sleep_after(1))
    health = tick.TickHealth()

    with pytest.raises(asyncio.CancelledError):
        await tick.run_tick_loop(interval=0, health=health, log=MemoryTurnLog())

    assert health.consecutive_failures == 1
    assert health.total_failures == 1


async def test_tick_logs_warning_below_escalation_threshold(
    db: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    below_threshold = tick._ESCALATION_THRESHOLD - 1
    monkeypatch.setattr(tick, "reconcile_runs", _always_fails)
    monkeypatch.setattr(tick.asyncio, "sleep", _sleep_after(below_threshold))
    health = tick.TickHealth()

    with (
        caplog.at_level(logging.WARNING, logger=tick.__name__),
        pytest.raises(asyncio.CancelledError),
    ):
        await tick.run_tick_loop(interval=0, health=health, log=MemoryTurnLog())

    assert health.consecutive_failures == below_threshold
    assert health.total_failures == below_threshold
    assert health.escalated is False
    assert health.last_failure_at is not None
    records = [r for r in caplog.records if r.name == tick.__name__]
    assert len(records) == below_threshold
    assert all(r.levelno == logging.WARNING for r in records)


async def test_tick_escalates_at_threshold(
    db: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    threshold = tick._ESCALATION_THRESHOLD
    monkeypatch.setattr(tick, "reconcile_runs", _always_fails)
    monkeypatch.setattr(tick.asyncio, "sleep", _sleep_after(threshold))
    health = tick.TickHealth()

    with (
        caplog.at_level(logging.WARNING, logger=tick.__name__),
        pytest.raises(asyncio.CancelledError),
    ):
        await tick.run_tick_loop(interval=0, health=health, log=MemoryTurnLog())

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
    db: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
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

    monkeypatch.setattr(tick, "reconcile_runs", _fails_then_recovers)
    monkeypatch.setattr(
        tick.asyncio, "sleep", _sleep_after(failures_before_recovery + 1)
    )
    health = tick.TickHealth()

    with (
        caplog.at_level(logging.INFO, logger=tick.__name__),
        pytest.raises(asyncio.CancelledError),
    ):
        await tick.run_tick_loop(interval=0, health=health, log=MemoryTurnLog())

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
    """Once ``reconcile_runs`` settles a linked run, the same tick evaluates
    its monitor, fires it, claims the delivery, and starts the resume turn."""
    user = add_user(db)
    project = Project(name="p")
    db.add(project)
    db.flush()

    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()

    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.COMPLETED)
    run = Run(
        id=flow_run_id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
    )
    db.add(run)
    db.commit()
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )

    turn_calls = capture_turn_specs(monkeypatch)

    monkeypatch.setattr(tick.asyncio, "sleep", _sleep_after(1))

    with pytest.raises(asyncio.CancelledError):
        # The loop's own `finally` awaits whatever delivery task it
        # scheduled just before this cancellation, so it has already
        # finished by the time this call returns, no separate gather is
        # needed here.
        await tick.run_tick_loop(
            interval=0,
            health=tick.TickHealth(),
            log=MemoryTurnLog(),
        )

    assert len(turn_calls) == 1
    assert turn_calls[0].session_id == session.id
    with new_session() as fresh:
        fresh_monitor = fresh.get(AgentMonitor, monitor.id)
        assert fresh_monitor.state == MonitorState.FIRED
        assert fresh_monitor.delivered_at is not None
        assert fresh_monitor.delivered_message_id is not None
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.COMPLETED
        assert monitors_module.active_monitors(fresh, [session.id]) == {}


# --- lifespan wiring ---------------------------------------------------------


def test_lifespan_exposes_tick_health_on_app_state(app_factory) -> None:
    """create_app's lifespan constructs the TickHealth and stores it on
    app.state, regardless of whether the tick loop actually starts. It also
    syncs the configured backends into the DB and loads them into
    app.state.backend_registry (local mode's sentinel here, since the unit
    suite always runs with the runs deps installed), and exposes the turn
    log and the local-serving object every route/health check reaches
    through app.state too."""
    app_factory()  # isolated sqlite db, migrated, settings patched onto tmp_path

    real_app = create_app()
    with TestClient(real_app):
        pass

    assert isinstance(real_app.state.tick_health, tick.TickHealth)
    assert isinstance(real_app.state.turn_log, MemoryTurnLog)
    assert isinstance(real_app.state.local_prefect, LocalPrefect)
    assert [probe.name for probe in real_app.state.health_probes] == [
        "database",
        "cache",
        "prefect",
        "worker",
        "agent",
        "exec_host",
        "reconcile",
    ]

    registry = real_app.state.backend_registry
    assert isinstance(registry, BackendRegistry)
    with new_session() as fresh:
        local_row = fresh.scalar(
            select(ComputeBackendRow).where(
                ComputeBackendRow.name == LOCAL_BACKEND_NAME
            )
        )
    assert local_row is not None
    assert registry.get_name(local_row.id) == LOCAL_BACKEND_NAME


# --- ReconcileProbe ----------------------------------------------------------


async def test_reconcile_probe_turns_unhealthy_after_three_consecutive_failures() -> (
    None
):
    health = tick.TickHealth()
    probe = tick.ReconcileProbe(health)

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
