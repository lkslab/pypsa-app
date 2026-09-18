"""Unit tests for the Prefect-state reconciliation poller.

reconcile_runs reads a batch of real Prefect flow runs (seeded through the
session's Prefect test harness, forced into whatever state a test needs) and
reconciles the matching Run rows against them. run_reconcile_loop wraps that
plus the agent-resume sweep. It is driven directly rather than through the
real `while True` by making its `asyncio.sleep` raise after one iteration.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from prefect import flow
from prefect.client.orchestration import get_client
from prefect.client.schemas.objects import StateType
from prefect.states import State
from sqlalchemy import select

import pypsa_app.backend.main as main_module
import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.database import new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import (
    AgentMonitor,
    AgentSession,
    MonitorKind,
    MonitorState,
    Project,
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
    UserRole,
    UserStatus,
    utcnow,
)
from pypsa_app.backend.services import run_reconcile
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.agent.turns import TurnRegistry
from pypsa_app.backend.services.backend_registry import (
    LOCAL_BACKEND_NAME,
    BackendRegistry,
)
from pypsa_app.backend.services.callback import PendingCallback
from pypsa_app.backend.services.compute import ComputeError, JobNotFoundError
from pypsa_app.backend.services.run_status import (
    REASON_NO_WORKER,
    REASON_RECORD_LOST,
    REASON_TIMED_OUT,
    REASON_WORKER_LOST,
)
from pypsa_app.backend.services.spawners import SpawnerMismatchError
from pypsa_app.backend.tasks.serving import LocalPrefect
from snakedispatch.models import HealthResponse, JobStatusResponse
from tests.helpers.compute import FakeComputeBackend, install_fake_backend
from tests.helpers.flows import new_flow_run

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.prefect


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


@flow(name="test-reconcile-noop")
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


def add_run(
    db: Session,
    *,
    run_id: uuid.UUID | None = None,
    status: RunStatus = RunStatus.RUNNING,
    callback_url: str | None = None,
    agent_session_id: uuid.UUID | None = None,
    project_id: uuid.UUID | None = None,
    backend_id: uuid.UUID | None = None,
) -> Run:
    if project_id is None:
        project = Project(name="p")
        db.add(project)
        db.flush()
        project_id = project.id
    run = Run(
        id=run_id or uuid.uuid4(),
        project_id=project_id,
        workflow="pypsa-eur",
        status=status,
        callback_url=callback_url,
        agent_session_id=agent_session_id,
        backend_id=backend_id,
    )
    db.add(run)
    db.commit()
    return run


def add_project_and_backend(db: Session) -> tuple[Project, SnakedispatchBackend]:
    """A project (for the probe's workdir) and a backend row to resolve."""
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}")
    backend = SnakedispatchBackend(
        name=f"b-{uuid.uuid4().hex[:6]}", url="http://backend.invalid", is_active=True
    )
    db.add_all([project, backend])
    db.commit()
    return project, backend


# --- forward-only per-state transitions -------------------------------------


@pytest.mark.parametrize(
    ("current", "state_type", "expected"),
    [
        # Advances: a later coarse stage always wins.
        (RunStatus.QUEUED, StateType.RUNNING, RunStatus.RUNNING),
        (RunStatus.QUEUED, StateType.CANCELLING, RunStatus.RUNNING),
        (RunStatus.QUEUED, StateType.COMPLETED, RunStatus.COMPLETED),
        (RunStatus.RUNNING, StateType.FAILED, RunStatus.FAILED),
        # Regression blocked: a RUNNING row never falls back to QUEUED.
        (RunStatus.RUNNING, StateType.SCHEDULED, RunStatus.RUNNING),
        (RunStatus.RUNNING, StateType.PENDING, RunStatus.RUNNING),
        # No-op: same coarse stage as already on the row.
        (RunStatus.RUNNING, StateType.RUNNING, RunStatus.RUNNING),
        (RunStatus.QUEUED, StateType.PAUSED, RunStatus.QUEUED),
    ],
)
async def test_reconcile_forward_only_transitions(
    db: Session,
    current: RunStatus,
    state_type: StateType,
    expected: RunStatus,
) -> None:
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, state_type)
    run = add_run(db, run_id=flow_run_id, status=current)

    await run_reconcile.reconcile_runs()

    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == expected


# --- missing flow runs -------------------------------------------------------


async def test_reconcile_missing_flow_run_marks_crashed_after_grace_period(
    db: Session,
) -> None:
    """A RUNNING row with no flow run, a stale heartbeat and nothing to probe
    (no project, no backend) is a dead worker, not just a lost record."""
    run = add_run(db, callback_url="http://listener.invalid/hook")
    run.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
    db.commit()

    callbacks = await run_reconcile.reconcile_runs()

    assert len(callbacks) == 1
    assert callbacks[0].payload == {"run_id": str(run.id), "status": "CRASHED"}
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.CRASHED
        assert row.status_reason == REASON_WORKER_LOST
        assert row.completed_at is not None


async def test_reconcile_missing_flow_run_within_grace_period_is_skipped(
    db: Session,
) -> None:
    """A row this young might just be waiting out Prefect's own read lag."""
    run = add_run(db)  # created_at defaults to "now"

    callbacks = await run_reconcile.reconcile_runs()

    assert callbacks == []
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.RUNNING


async def test_reconcile_flow_run_reporting_crashed_ignores_the_grace_period(
    db: Session,
) -> None:
    """Prefect itself reporting CRASHED is real data, unlike a merely-missing
    flow run — it needs no age check to be trusted."""
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.CRASHED)
    run = add_run(
        db, run_id=flow_run_id, callback_url="http://listener.invalid/hook"
    )  # freshly created, well within the grace window

    callbacks = await run_reconcile.reconcile_runs()

    assert len(callbacks) == 1
    assert callbacks[0].payload["status"] == "CRASHED"
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.CRASHED
        # A state Prefect itself reported carries no forced-terminal reason,
        # unlike the missing-flow-run case just above.
        assert row.status_reason is None


# --- stale heartbeat: the dead-worker case ----------------------------------
#
# Prefect 3 runners heartbeat nothing back by default, so a SIGKILLed worker
# leaves its flow run RUNNING forever and coarse_from_prefect_state alone
# never catches it. The app-level heartbeat on the row is what does.


async def test_reconcile_stale_heartbeat_on_running_row_marks_crashed(
    db: Session,
) -> None:
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.RUNNING)
    run = add_run(db, run_id=flow_run_id, callback_url="http://listener.invalid/hook")
    run.heartbeat_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
    db.commit()

    callbacks = await run_reconcile.reconcile_runs()

    assert len(callbacks) == 1
    assert callbacks[0].payload == {"run_id": str(run.id), "status": "CRASHED"}
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.CRASHED
        assert row.status_reason == REASON_WORKER_LOST
        assert row.completed_at is not None
    async with get_client() as client:
        flow_run = await client.read_flow_run(flow_run_id)
    assert flow_run.state_type in (StateType.CANCELLING, StateType.CANCELLED)


async def test_reconcile_fresh_heartbeat_on_running_row_is_untouched(
    db: Session,
) -> None:
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.RUNNING)
    run = add_run(db, run_id=flow_run_id)
    run.heartbeat_at = datetime.now(UTC).replace(tzinfo=None)
    db.commit()

    callbacks = await run_reconcile.reconcile_runs()

    assert callbacks == []
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.RUNNING


async def test_reconcile_fresh_heartbeat_overrides_stale_started_and_created_at(
    db: Session,
) -> None:
    """The fallback (heartbeat_at, then started_at, then created_at) only ever
    reaches started_at/created_at when heartbeat_at itself is None. A fresh
    heartbeat must win even when both of those are old — e.g. a clone that
    has been running for minutes, well past _HEARTBEAT_STALE, but is still
    bumping the row just fine."""
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.RUNNING)
    run = add_run(db, run_id=flow_run_id)
    old = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=600)
    run.created_at = old
    run.started_at = old
    run.heartbeat_at = datetime.now(UTC).replace(tzinfo=None)
    db.commit()

    callbacks = await run_reconcile.reconcile_runs()

    assert callbacks == []
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.RUNNING


async def test_reconcile_queued_row_with_stale_everything_is_untouched(
    db: Session,
) -> None:
    """A queued flow run legitimately waits for a worker to return; a row that
    never started has no heartbeat to give yet, which is not a dead worker."""
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.SCHEDULED)
    run = add_run(db, run_id=flow_run_id, status=RunStatus.QUEUED)
    run.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
    db.commit()

    callbacks = await run_reconcile.reconcile_runs()

    assert callbacks == []
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.QUEUED


# --- queue-age and duration caps --------------------------------------------
#
# Both thresholds are server settings, shrunk per test through app_factory so
# a real clock never has to be waited out. Each test builds its own app (and
# thus its own tmp_path database) rather than using the file's shared `db`
# fixture, which depends on the plain, default-threshold `app` fixture above.


async def test_reconcile_queued_row_past_queue_age_cap_with_no_worker_fails(
    app_factory,
) -> None:
    app_factory(run_max_queue_age=5, run_max_duration=100_000)
    flow_run_id = _new_flow_run()
    with new_session() as db:
        run = add_run(
            db,
            run_id=flow_run_id,
            status=RunStatus.QUEUED,
            callback_url="http://listener.invalid/hook",
        )
        run.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=10)
        db.commit()
        run_id = run.id

    callbacks = await run_reconcile.reconcile_runs()

    assert len(callbacks) == 1
    assert callbacks[0].payload == {"run_id": str(run_id), "status": "FAILED"}
    with new_session() as fresh:
        row = fresh.get(Run, run_id)
        assert row.status == RunStatus.FAILED
        assert row.status_reason == REASON_NO_WORKER
        assert row.completed_at is not None
    async with get_client() as client:
        flow_run = await client.read_flow_run(flow_run_id)
    assert flow_run.state_type in (StateType.CANCELLING, StateType.CANCELLED)


async def test_reconcile_queued_row_past_cap_untouched_with_another_fresh_worker(
    app_factory,
) -> None:
    """Some other run's fresh heartbeat proves a worker is alive out there, so
    this queued row is not yet given up on."""
    app_factory(run_max_queue_age=5, run_max_duration=100_000)
    queued_flow_run_id = _new_flow_run()
    running_flow_run_id = _new_flow_run()
    await _set_state(running_flow_run_id, StateType.RUNNING)
    with new_session() as db:
        queued = add_run(db, run_id=queued_flow_run_id, status=RunStatus.QUEUED)
        queued.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(
            seconds=10
        )
        running = add_run(db, run_id=running_flow_run_id, status=RunStatus.RUNNING)
        running.heartbeat_at = datetime.now(UTC).replace(tzinfo=None)
        db.commit()
        queued_id = queued.id

    callbacks = await run_reconcile.reconcile_runs()

    assert callbacks == []
    with new_session() as fresh:
        row = fresh.get(Run, queued_id)
        assert row.status == RunStatus.QUEUED
        assert row.status_reason is None


async def test_reconcile_queued_and_its_only_stale_worker_both_force_terminal(
    app_factory,
) -> None:
    """When the only RUNNING row's heartbeat is itself stale, it CRASHES and
    a queued row past the cap FAILS in the same pass. It was never actually
    proof of a live worker."""
    app_factory(run_max_queue_age=5, run_max_duration=100_000)
    queued_flow_run_id = _new_flow_run()
    running_flow_run_id = _new_flow_run()
    await _set_state(running_flow_run_id, StateType.RUNNING)
    with new_session() as db:
        queued = add_run(
            db,
            run_id=queued_flow_run_id,
            status=RunStatus.QUEUED,
            callback_url="http://listener.invalid/hook",
        )
        queued.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(
            seconds=10
        )
        running = add_run(
            db,
            run_id=running_flow_run_id,
            status=RunStatus.RUNNING,
            callback_url="http://listener.invalid/hook",
        )
        running.heartbeat_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(
            seconds=200
        )
        db.commit()
        queued_id, running_id = queued.id, running.id

    callbacks = await run_reconcile.reconcile_runs()

    assert {cb.payload["run_id"]: cb.payload["status"] for cb in callbacks} == {
        str(queued_id): "FAILED",
        str(running_id): "CRASHED",
    }
    with new_session() as fresh:
        queued_row = fresh.get(Run, queued_id)
        assert queued_row.status == RunStatus.FAILED
        assert queued_row.status_reason == REASON_NO_WORKER
        running_row = fresh.get(Run, running_id)
        assert running_row.status == RunStatus.CRASHED
        assert running_row.status_reason == REASON_WORKER_LOST


async def test_reconcile_running_row_past_duration_cap_with_fresh_heartbeat_times_out(
    app_factory,
) -> None:
    app_factory(run_max_queue_age=100_000, run_max_duration=5)
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.RUNNING)
    with new_session() as db:
        run = add_run(
            db,
            run_id=flow_run_id,
            status=RunStatus.RUNNING,
            callback_url="http://listener.invalid/hook",
        )
        now = datetime.now(UTC).replace(tzinfo=None)
        run.started_at = now - timedelta(seconds=10)
        run.heartbeat_at = now
        db.commit()
        run_id = run.id

    callbacks = await run_reconcile.reconcile_runs()

    assert len(callbacks) == 1
    assert callbacks[0].payload == {"run_id": str(run_id), "status": "FAILED"}
    with new_session() as fresh:
        row = fresh.get(Run, run_id)
        assert row.status == RunStatus.FAILED
        assert row.status_reason == REASON_TIMED_OUT
    async with get_client() as client:
        flow_run = await client.read_flow_run(flow_run_id)
    assert flow_run.state_type in (StateType.CANCELLING, StateType.CANCELLED)


async def test_reconcile_running_row_without_started_at_is_never_timed_out(
    app_factory,
) -> None:
    """An HPC wrapper flow whose job is still PENDING on the cluster reads
    RUNNING with no started_at yet. The duration cap must not fire on it."""
    app_factory(run_max_queue_age=100_000, run_max_duration=5)
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.RUNNING)
    with new_session() as db:
        run = add_run(db, run_id=flow_run_id, status=RunStatus.RUNNING)
        now = datetime.now(UTC).replace(tzinfo=None)
        run.created_at = now - timedelta(seconds=10)
        run.heartbeat_at = now
        db.commit()
        run_id = run.id

    callbacks = await run_reconcile.reconcile_runs()

    assert callbacks == []
    with new_session() as fresh:
        row = fresh.get(Run, run_id)
        assert row.status == RunStatus.RUNNING
        assert row.status_reason is None


async def test_reconcile_running_row_past_duration_cap_with_stale_heartbeat_crashes(
    app_factory,
) -> None:
    """A dead worker reads as crashed, not timed out, even past the duration
    cap too. The heartbeat rule precedes the duration rule."""
    app_factory(run_max_queue_age=100_000, run_max_duration=5)
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.RUNNING)
    with new_session() as db:
        run = add_run(
            db,
            run_id=flow_run_id,
            status=RunStatus.RUNNING,
            callback_url="http://listener.invalid/hook",
        )
        now = datetime.now(UTC).replace(tzinfo=None)
        run.started_at = now - timedelta(seconds=10)
        run.heartbeat_at = now - timedelta(seconds=200)
        db.commit()
        run_id = run.id

    callbacks = await run_reconcile.reconcile_runs()

    assert len(callbacks) == 1
    assert callbacks[0].payload == {"run_id": str(run_id), "status": "CRASHED"}
    with new_session() as fresh:
        row = fresh.get(Run, run_id)
        assert row.status == RunStatus.CRASHED
        assert row.status_reason == REASON_WORKER_LOST


async def test_reconcile_forced_terminal_row_is_excluded_from_the_next_pass(
    app_factory,
) -> None:
    app_factory(run_max_queue_age=5, run_max_duration=100_000)
    flow_run_id = _new_flow_run()
    with new_session() as db:
        run = add_run(db, run_id=flow_run_id, status=RunStatus.QUEUED)
        run.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=10)
        db.commit()
        run_id = run.id

    first = await run_reconcile.reconcile_runs()
    second = await run_reconcile.reconcile_runs()

    assert len(first) == 0  # no callback_url, but still forced FAILED
    assert second == []
    with new_session() as fresh:
        assert fresh.get(Run, run_id).status == RunStatus.FAILED


async def test_reconcile_cancel_failure_for_one_id_does_not_drop_others(
    app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One id's cancel raising must not lose the callbacks already committed,
    nor stop the reconcile pass from asking Prefect to cancel the rest."""
    app_factory(run_max_queue_age=5, run_max_duration=100_000)
    flow_run_id_a = _new_flow_run()
    flow_run_id_b = _new_flow_run()
    with new_session() as db:
        now = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=10)
        run_a = add_run(
            db,
            run_id=flow_run_id_a,
            status=RunStatus.QUEUED,
            callback_url="http://listener.invalid/hook",
        )
        run_a.created_at = now
        run_b = add_run(
            db,
            run_id=flow_run_id_b,
            status=RunStatus.QUEUED,
            callback_url="http://listener.invalid/hook",
        )
        run_b.created_at = now
        db.commit()
        id_a, id_b = run_a.id, run_b.id

    cancelled: list[uuid.UUID] = []
    real_cancel = run_reconcile.cancel_prefect_run

    async def _flaky(flow_run_id: uuid.UUID) -> None:
        cancelled.append(flow_run_id)
        if flow_run_id == id_a:
            msg = "prefect unreachable"
            raise RuntimeError(msg)
        await real_cancel(flow_run_id)

    monkeypatch.setattr(run_reconcile, "cancel_prefect_run", _flaky)

    callbacks = await run_reconcile.reconcile_runs()

    assert {cb.payload["run_id"] for cb in callbacks} == {str(id_a), str(id_b)}
    assert set(cancelled) == {id_a, id_b}


# --- probe-and-adopt: re-adoption after a worker restart ----------------------
#
# A worker-lost signal (stale heartbeat, or a missing flow run on a RUNNING
# row) no longer crashes the row outright: the compute backend is probed
# first, and only a failed probe means dead. A live probe dispatches the
# adoption flow and bumps the heartbeat instead.


def _record_dispatches(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    dispatched: list[uuid.UUID] = []

    async def _dispatch(run_id: uuid.UUID) -> None:
        dispatched.append(run_id)

    monkeypatch.setattr(run_reconcile, "dispatch_adoption", _dispatch)
    return dispatched


async def test_reconcile_stale_heartbeat_with_live_probe_adopts_instead_of_crashing(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, backend = add_project_and_backend(db)
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.RUNNING)
    run = add_run(
        db,
        run_id=flow_run_id,
        callback_url="http://listener.invalid/hook",
        project_id=project.id,
        backend_id=backend.id,
    )
    stale = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
    run.heartbeat_at = stale
    db.commit()
    install_fake_backend(
        monkeypatch,
        FakeComputeBackend([JobStatusResponse(job_id="x", state="running")]),
    )
    dispatched = _record_dispatches(monkeypatch)

    callbacks = await run_reconcile.reconcile_runs()

    assert callbacks == []
    assert dispatched == [run.id]
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.RUNNING
        assert row.status_reason is None
        # Bumped on dispatch, so the stale rule stays quiet for a full window
        # instead of re-dispatching adoption every pass.
        assert row.heartbeat_at > stale
    async with get_client() as client:
        flow_run = await client.read_flow_run(flow_run_id)
    assert flow_run.state_type is StateType.RUNNING


async def test_reconcile_exited_probe_also_adopts_for_the_final_drain(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job that finished unmonitored still needs its tail drained and a real
    finalize; the adoption flow is what does both."""
    project, backend = add_project_and_backend(db)
    run = add_run(db, project_id=project.id, backend_id=backend.id)
    run.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
    db.commit()
    install_fake_backend(
        monkeypatch,
        FakeComputeBackend(
            [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
        ),
    )
    dispatched = _record_dispatches(monkeypatch)

    callbacks = await run_reconcile.reconcile_runs()

    assert callbacks == []
    assert dispatched == [run.id]
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.RUNNING


async def test_reconcile_stale_heartbeat_with_dead_probe_crashes_worker_lost(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, backend = add_project_and_backend(db)
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.RUNNING)
    run = add_run(
        db,
        run_id=flow_run_id,
        callback_url="http://listener.invalid/hook",
        project_id=project.id,
        backend_id=backend.id,
    )
    run.heartbeat_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
    db.commit()
    install_fake_backend(
        monkeypatch, FakeComputeBackend([JobNotFoundError(404, "gone")])
    )
    dispatched = _record_dispatches(monkeypatch)

    callbacks = await run_reconcile.reconcile_runs()

    assert dispatched == []
    assert len(callbacks) == 1
    assert callbacks[0].payload == {"run_id": str(run.id), "status": "CRASHED"}
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.CRASHED
        assert row.status_reason == REASON_WORKER_LOST
        assert row.completed_at is not None
    async with get_client() as client:
        flow_run = await client.read_flow_run(flow_run_id)
    assert flow_run.state_type in (StateType.CANCELLING, StateType.CANCELLED)


async def test_reconcile_transient_probe_error_leaves_the_row_for_the_next_pass(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A probe failing transiently (a launcher still booting after the very
    restart that made the heartbeat stale) proves nothing about the process:
    the row is neither crashed nor adopted, and the still-stale heartbeat
    makes the next pass probe again."""
    project, backend = add_project_and_backend(db)
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.RUNNING)
    run = add_run(
        db,
        run_id=flow_run_id,
        callback_url="http://listener.invalid/hook",
        project_id=project.id,
        backend_id=backend.id,
    )
    stale = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
    run.heartbeat_at = stale
    db.commit()
    install_fake_backend(
        monkeypatch, FakeComputeBackend([ComputeError(503, "backend restarting")])
    )
    dispatched = _record_dispatches(monkeypatch)

    callbacks = await run_reconcile.reconcile_runs()

    assert callbacks == []
    assert dispatched == []
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.RUNNING
        assert row.heartbeat_at == stale


async def test_reconcile_missing_flow_run_with_fresh_heartbeat_is_adopted_state(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing flow run past the lag on a RUNNING row whose heartbeat is
    fresh is exactly "an adoption flow is monitoring it": untouched, and no
    second adoption dispatched."""
    project, backend = add_project_and_backend(db)
    run = add_run(db, project_id=project.id, backend_id=backend.id)
    run.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
    run.heartbeat_at = datetime.now(UTC).replace(tzinfo=None)
    db.commit()
    dispatched = _record_dispatches(monkeypatch)

    callbacks = await run_reconcile.reconcile_runs()

    assert callbacks == []
    assert dispatched == []
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.RUNNING
        assert row.status_reason is None


async def test_reconcile_missing_flow_run_queued_row_still_crashes_without_probe(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, backend = add_project_and_backend(db)
    run = add_run(
        db, status=RunStatus.QUEUED, project_id=project.id, backend_id=backend.id
    )
    run.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
    db.commit()
    dispatched = _record_dispatches(monkeypatch)

    await run_reconcile.reconcile_runs()

    assert dispatched == []
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.CRASHED
        assert row.status_reason == REASON_RECORD_LOST


async def test_reconcile_failed_adoption_dispatch_leaves_the_row_for_the_next_pass(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, backend = add_project_and_backend(db)
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.RUNNING)
    run = add_run(db, run_id=flow_run_id, project_id=project.id, backend_id=backend.id)
    stale = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
    run.heartbeat_at = stale
    db.commit()
    install_fake_backend(
        monkeypatch,
        FakeComputeBackend([JobStatusResponse(job_id="x", state="running")]),
    )

    async def _boom(_run_id: uuid.UUID) -> None:
        msg = "run backend starting up"
        raise RuntimeError(msg)

    monkeypatch.setattr(run_reconcile, "dispatch_adoption", _boom)

    callbacks = await run_reconcile.reconcile_runs()

    assert callbacks == []
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.RUNNING
        # Heartbeat unbumped, so the stale rule fires again next pass and the
        # dispatch is retried.
        assert row.heartbeat_at == stale


class _SettlesRowThenRaises(FakeComputeBackend):
    """A probe double simulating the run's own flow settling the row between
    the reconcile pass's first write and the dead-path write."""

    def __init__(self, run_id: uuid.UUID) -> None:
        super().__init__([])
        self._run_id = run_id

    def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        with new_session() as fresh:
            row = fresh.get(Run, self._run_id)
            row.status = RunStatus.COMPLETED
            row.completed_at = utcnow()
            fresh.commit()
        raise JobNotFoundError(404, "gone")


async def test_reconcile_dead_path_does_not_clobber_a_row_settled_between_passes(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, backend = add_project_and_backend(db)
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.RUNNING)
    run = add_run(
        db,
        run_id=flow_run_id,
        callback_url="http://listener.invalid/hook",
        project_id=project.id,
        backend_id=backend.id,
    )
    run.heartbeat_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
    db.commit()
    install_fake_backend(monkeypatch, _SettlesRowThenRaises(run.id))
    dispatched = _record_dispatches(monkeypatch)

    callbacks = await run_reconcile.reconcile_runs()

    assert callbacks == []
    assert dispatched == []
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.COMPLETED
        assert row.status_reason is None


# --- callbacks ----------------------------------------------------------


async def test_reconcile_fires_callback_once_on_fresh_terminal(db: Session) -> None:
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.COMPLETED)
    run = add_run(db, run_id=flow_run_id, callback_url="http://listener.invalid/hook")

    first = await run_reconcile.reconcile_runs()
    second = await run_reconcile.reconcile_runs()

    assert len(first) == 1
    assert isinstance(first[0], PendingCallback)
    assert first[0].url == "http://listener.invalid/hook"
    assert first[0].payload == {"run_id": str(run.id), "status": "COMPLETED"}
    assert second == []  # the row is terminal now, excluded from the next pass
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.COMPLETED


async def test_reconcile_no_callback_without_a_callback_url(db: Session) -> None:
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.COMPLETED)
    run = add_run(db, run_id=flow_run_id, callback_url=None)

    callbacks = await run_reconcile.reconcile_runs()

    assert callbacks == []
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.COMPLETED


async def test_reconcile_no_non_terminal_runs_returns_empty(db: Session) -> None:
    add_run(db, status=RunStatus.COMPLETED)

    callbacks = await run_reconcile.reconcile_runs()

    assert callbacks == []


# --- batching and the select/write race -------------------------------------


async def test_reconcile_batches_flow_run_queries_past_the_page_cap(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page cap smaller than the id count must not silently drop the tail
    into "missing" and falsely mark it CRASHED; chunking must cover every id."""
    monkeypatch.setattr(run_reconcile, "_FLOW_RUN_QUERY_BATCH", 2)
    runs = []
    for _ in range(5):
        flow_run_id = _new_flow_run()
        await _set_state(flow_run_id, StateType.RUNNING)
        runs.append(add_run(db, run_id=flow_run_id, status=RunStatus.QUEUED))

    await run_reconcile.reconcile_runs()

    with new_session() as fresh:
        for run in runs:
            assert fresh.get(Run, run.id).status == RunStatus.RUNNING


async def test_reconcile_does_not_overwrite_a_row_settled_between_select_and_write(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row a flow itself finishes between the poller's select and its write
    must not be clobbered, and must not double-fire a callback on top of the
    flow's own."""
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.CRASHED)
    run = add_run(
        db,
        run_id=flow_run_id,
        status=RunStatus.RUNNING,
        callback_url="http://listener.invalid/hook",
    )

    real_select = run_reconcile._select_non_terminal_ids

    def _select_then_settle() -> list[uuid.UUID]:
        ids = real_select()
        # Simulates the owning flow winning the race: it settles the row with
        # its own real terminal status right after the poller's select ran.
        with new_session() as fresh:
            row = fresh.get(Run, run.id)
            row.status = RunStatus.COMPLETED
            fresh.commit()
        return ids

    monkeypatch.setattr(run_reconcile, "_select_non_terminal_ids", _select_then_settle)

    callbacks = await run_reconcile.reconcile_runs()

    assert callbacks == []
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.COMPLETED


# --- run_reconcile_loop: reconcile + monitor delivery -----------------------


async def test_run_reconcile_loop_settles_and_delivers_a_run_monitor(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once reconcile_runs settles a linked run, the same loop iteration
    evaluates its monitor, fires it, claims the delivery, and starts the
    resume turn."""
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

    turn_calls: list[dict[str, object]] = []
    turns = TurnRegistry()
    monkeypatch.setattr(turns, "start", lambda **kwargs: turn_calls.append(kwargs))

    real_sleep = asyncio.sleep
    sleep_calls = 0

    async def fake_sleep(_interval: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls > 1:
            raise asyncio.CancelledError
        await real_sleep(0)

    monkeypatch.setattr(run_reconcile.asyncio, "sleep", fake_sleep)

    with pytest.raises(asyncio.CancelledError):
        # The loop's own `finally` awaits whatever delivery task it
        # scheduled just before this cancellation, so it has already
        # finished by the time this call returns; no separate gather is
        # needed here.
        await run_reconcile.run_reconcile_loop(
            interval=0,
            health=run_reconcile.ReconcileHealth(),
            turns=turns,
        )

    assert len(turn_calls) == 1
    assert turn_calls[0]["session_id"] == session.id
    with new_session() as fresh:
        fresh_monitor = fresh.get(AgentMonitor, monitor.id)
        assert fresh_monitor.state == MonitorState.FIRED
        assert fresh_monitor.delivered_at is not None
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.COMPLETED


# --- run_reconcile_loop: failure escalation ---------------------------------
#
# ReconcileHealth is a plain counter the loop mutates in place. Each test
# drives run_reconcile_loop directly with reconcile_runs monkeypatched and
# asyncio.sleep raising CancelledError after a fixed number of iterations,
# same seam as the resume-sweep test above.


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


async def _always_fails() -> list[PendingCallback]:
    msg = "boom"
    raise RuntimeError(msg)


async def test_run_reconcile_loop_logs_warning_below_escalation_threshold(
    db: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    below_threshold = run_reconcile._ESCALATION_THRESHOLD - 1
    monkeypatch.setattr(run_reconcile, "reconcile_runs", _always_fails)
    monkeypatch.setattr(run_reconcile.asyncio, "sleep", _sleep_after(below_threshold))
    health = run_reconcile.ReconcileHealth()

    with (
        caplog.at_level(logging.WARNING, logger=run_reconcile.__name__),
        pytest.raises(asyncio.CancelledError),
    ):
        await run_reconcile.run_reconcile_loop(
            interval=0, health=health, turns=TurnRegistry()
        )

    assert health.consecutive_failures == below_threshold
    assert health.total_failures == below_threshold
    assert health.escalated is False
    assert health.last_failure_at is not None
    records = [r for r in caplog.records if r.name == run_reconcile.__name__]
    assert len(records) == below_threshold
    assert all(r.levelno == logging.WARNING for r in records)


async def test_run_reconcile_loop_escalates_at_threshold(
    db: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    threshold = run_reconcile._ESCALATION_THRESHOLD
    monkeypatch.setattr(run_reconcile, "reconcile_runs", _always_fails)
    monkeypatch.setattr(run_reconcile.asyncio, "sleep", _sleep_after(threshold))
    health = run_reconcile.ReconcileHealth()

    with (
        caplog.at_level(logging.WARNING, logger=run_reconcile.__name__),
        pytest.raises(asyncio.CancelledError),
    ):
        await run_reconcile.run_reconcile_loop(
            interval=0, health=health, turns=TurnRegistry()
        )

    assert health.consecutive_failures == threshold
    assert health.escalated is True
    records = [r for r in caplog.records if r.name == run_reconcile.__name__]
    error_records = [r for r in records if r.levelno == logging.ERROR]
    warning_records = [r for r in records if r.levelno == logging.WARNING]
    assert len(error_records) == 1
    assert str(threshold) in error_records[0].getMessage()
    assert len(warning_records) == threshold - 1


async def test_run_reconcile_loop_recovers_after_failures_resets_counter(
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

    monkeypatch.setattr(run_reconcile, "reconcile_runs", _fails_then_recovers)
    monkeypatch.setattr(
        run_reconcile.asyncio, "sleep", _sleep_after(failures_before_recovery + 1)
    )
    health = run_reconcile.ReconcileHealth()

    with (
        caplog.at_level(logging.INFO, logger=run_reconcile.__name__),
        pytest.raises(asyncio.CancelledError),
    ):
        await run_reconcile.run_reconcile_loop(
            interval=0, health=health, turns=TurnRegistry()
        )

    assert health.consecutive_failures == 0
    assert health.total_failures == failures_before_recovery
    assert health.passes == 1
    records = [r for r in caplog.records if r.name == run_reconcile.__name__]
    info_records = [r for r in records if r.levelno == logging.INFO]
    assert len(info_records) == 1
    assert str(failures_before_recovery) in info_records[0].getMessage()


# --- lifespan wiring ---------------------------------------------------------


def test_lifespan_exposes_reconcile_health_on_app_state(app_factory) -> None:
    """create_app's lifespan constructs the ReconcileHealth and stores it on
    app.state, regardless of whether the reconcile loop actually starts. It
    also syncs the configured backends into the DB and loads them into
    app.state.backend_registry (local mode's sentinel here, since the unit
    suite always runs with the runs deps installed), and exposes the turn
    registry and the local-serving object every route/health check reaches
    through app.state too."""
    app_factory()  # isolated sqlite db, migrated, settings patched onto tmp_path

    real_app = create_app(settings_module.settings)
    with TestClient(real_app):
        pass

    assert isinstance(real_app.state.reconcile_health, run_reconcile.ReconcileHealth)
    assert isinstance(real_app.state.turns, TurnRegistry)
    assert isinstance(real_app.state.local_prefect, LocalPrefect)

    registry = real_app.state.backend_registry
    assert isinstance(registry, BackendRegistry)
    with new_session() as fresh:
        local_row = fresh.scalar(
            select(SnakedispatchBackend).where(
                SnakedispatchBackend.name == LOCAL_BACKEND_NAME
            )
        )
    assert local_row is not None
    assert registry.get_name(local_row.id) == LOCAL_BACKEND_NAME


def test_lifespan_refuses_to_boot_on_a_spawner_mismatch(
    app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`verify_agent_runtime` raising during the lifespan (right after the
    backend-registry sync) must stop the app from ever serving, the same
    `RuntimeError` idiom the rate-limit storage check already uses."""
    app_factory()  # isolated sqlite db, migrated, settings patched onto tmp_path

    async def _raise(_settings: object) -> None:
        msg = (
            "AGENT_EXEC_RUNTIME=microvm but the agent service reports runtime disabled"
        )
        raise SpawnerMismatchError(msg)

    monkeypatch.setattr(main_module, "verify_agent_runtime", _raise)

    app = create_app(settings_module.settings)
    with (
        pytest.raises(RuntimeError, match="AGENT_EXEC_RUNTIME"),
        TestClient(app),
    ):
        pass


def test_lifespan_refuses_to_boot_on_a_launcher_capacity_mismatch(
    app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`verify_launcher_runtimes` raising during the lifespan (right after
    `verify_agent_runtime`) must stop the app from ever serving, the same
    `RuntimeError` idiom the spawner-mismatch check already uses."""
    app_factory()  # isolated sqlite db, migrated, settings patched onto tmp_path

    def _raise(_settings: object, _registry: object) -> None:
        msg = "RUN_VM_SLOTS=2 exceeds the hard cap max_vms=1 of compute backend cluster"
        raise SpawnerMismatchError(msg)

    monkeypatch.setattr(main_module, "verify_launcher_runtimes", _raise)

    app = create_app(settings_module.settings)
    with (
        pytest.raises(RuntimeError, match="RUN_VM_SLOTS"),
        TestClient(app),
    ):
        pass


def test_lifespan_refuses_to_boot_when_run_vm_limits_cannot_be_created(
    app_factory,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
) -> None:
    """`ensure_run_vm_limits` raising during the lifespan (server mode, a
    configured backend) must stop the app from ever serving, the same
    `RuntimeError` idiom the rate-limit storage and spawner-mismatch checks
    already use. Server mode's own boot dependencies (Redis for sessions,
    real backend HTTP health) are faked out, since only the run-VM-limits
    gate is under test here.
    """
    app_factory(
        mode="server",
        ratelimit_enabled=False,
        snakedispatch_backends="fake=http://backend.invalid",
    )
    monkeypatch.setattr(
        main_module,
        "get_cache_service",
        lambda: SimpleNamespace(ping=lambda: True),
    )
    install_fake_backend(
        monkeypatch,
        FakeComputeBackend(
            health_response=HealthResponse(
                status="ok", transport=True, runtime="disabled"
            )
        ),
    )

    async def _raise(**_kwargs: object) -> None:
        msg = "boom"
        raise RuntimeError(msg)

    monkeypatch.setattr(main_module, "ensure_run_vm_limits", _raise)

    app = create_app(settings_module.settings)
    with (
        pytest.raises(RuntimeError, match="Prefect API unreachable"),
        TestClient(app),
    ):
        pass
