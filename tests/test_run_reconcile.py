"""Unit tests for the Prefect-state reconciliation poller.

reconcile_runs reads a batch of real Prefect flow runs (seeded through the
session's Prefect test harness, forced into whatever state a test needs) and
reconciles the matching Run rows against them. The periodic tick loop that
wraps it plus the agent monitor-evaluation and resume-delivery sweep lives in
``tasks/tick.py`` and is covered by ``test_tick.py`` instead; this file is
pure ``reconcile_runs`` behavior.
"""

from __future__ import annotations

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
    BackendType,
    ComputeBackendRow,
    Project,
    Run,
    RunStatus,
    User,
    UserRole,
    UserStatus,
    utcnow,
)
from pypsa_app.backend.services.runs import reconcile
from pypsa_app.backend.services.runs.backend_registry import LOCAL_BACKEND_NAME
from pypsa_app.backend.services.runs.backends_file import BackendsFileError
from pypsa_app.backend.services.runs.callback import PendingCallback
from pypsa_app.backend.services.runs.compute import ComputeError, JobNotFoundError
from pypsa_app.backend.services.runs.spawners import SpawnerMismatchError
from pypsa_app.backend.services.runs.status import (
    REASON_NO_WORKER,
    REASON_RECORD_LOST,
    REASON_TIMED_OUT,
    REASON_WORKER_LOST,
)
from runner.models import HealthResponse, JobStatusResponse
from tests.helpers.compute import FakeComputeBackend, install_fake_backend
from tests.helpers.flows import new_flow_run

if TYPE_CHECKING:
    from pathlib import Path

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


def add_project_and_backend(db: Session) -> tuple[Project, ComputeBackendRow]:
    """A project (for the probe's workdir) and a backend row to resolve."""
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}")
    backend = ComputeBackendRow(
        name=f"b-{uuid.uuid4().hex[:6]}",
        type=BackendType.SLURM_SSH,
        is_active=True,
    )
    db.add_all([project, backend])
    db.commit()
    return project, backend


# --- forward-only per-state transitions -------------------------------------


@pytest.mark.parametrize(
    ("current", "state_type", "expected"),
    [
        # A terminal mapped status always wins, whatever the row currently is.
        (RunStatus.QUEUED, StateType.COMPLETED, RunStatus.COMPLETED),
        (RunStatus.RUNNING, StateType.FAILED, RunStatus.FAILED),
        (RunStatus.RUNNING, StateType.COMPLETED, RunStatus.COMPLETED),
        # Forward step: Prefect RUNNING/CANCELLING never promotes a QUEUED
        # row on its own — that only happens once the row's own launch
        # writes RUNNING.
        (RunStatus.QUEUED, StateType.RUNNING, RunStatus.QUEUED),
        (RunStatus.QUEUED, StateType.CANCELLING, RunStatus.QUEUED),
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

    await reconcile.reconcile_runs()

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

    callbacks = await reconcile.reconcile_runs()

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

    callbacks = await reconcile.reconcile_runs()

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

    callbacks = await reconcile.reconcile_runs()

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

    callbacks = await reconcile.reconcile_runs()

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

    callbacks = await reconcile.reconcile_runs()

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

    callbacks = await reconcile.reconcile_runs()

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

    callbacks = await reconcile.reconcile_runs()

    assert callbacks == []
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.QUEUED


# --- queued rows waiting on a lock stay alive -------------------------------
#
# A run blocked behind its project's lock or a VM slot has a Prefect flow
# that is genuinely RUNNING (`_acquire_or_take_over`'s wait loop), but the row
# itself must stay QUEUED until its own `launch` writes RUNNING, and must
# still be caught as worker-lost if that flow dies mid-wait.


async def test_reconcile_queued_row_running_flow_stays_queued_while_fresh(
    db: Session,
) -> None:
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.RUNNING)
    run = add_run(db, run_id=flow_run_id, status=RunStatus.QUEUED)
    run.heartbeat_at = datetime.now(UTC).replace(tzinfo=None)
    db.commit()

    first = await reconcile.reconcile_runs()
    second = await reconcile.reconcile_runs()

    assert first == []
    assert second == []
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.QUEUED


async def test_reconcile_queued_row_stale_heartbeat_crashes_and_releases_lease(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A QUEUED row whose flow is RUNNING but has stopped heartbeating is
    caught by rule 1 the same as a RUNNING row would be: probed, and forced
    CRASHED once the probe proves the job gone. Its stored lease is released
    (the job is dead, its slots are not worth keeping) and cleared."""
    project, backend = add_project_and_backend(db)
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.RUNNING)
    run = add_run(
        db,
        run_id=flow_run_id,
        status=RunStatus.QUEUED,
        callback_url="http://listener.invalid/hook",
        project_id=project.id,
        backend_id=backend.id,
    )
    run.heartbeat_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
    lease_id = uuid.uuid4()
    run.concurrency_lease_id = lease_id
    db.commit()
    install_fake_backend(
        monkeypatch, FakeComputeBackend([JobNotFoundError(404, "gone")])
    )
    released: list[uuid.UUID] = []
    monkeypatch.setattr(reconcile, "release_lease", released.append)

    callbacks = await reconcile.reconcile_runs()

    assert len(callbacks) == 1
    assert callbacks[0].payload == {"run_id": str(run.id), "status": "CRASHED"}
    assert released == [lease_id]
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.CRASHED
        assert row.status_reason == REASON_WORKER_LOST
        assert row.concurrency_lease_id is None


async def test_reconcile_queued_row_with_fresh_flow_start_time_is_not_probed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_heartbeat_stale` falls back to the flow run's own `start_time` before
    `started_at`/`created_at`, so a flow that just started reads as alive
    even though the row's own heartbeat has never been set and its
    `created_at` is old — closing the window a tick landing right after
    pickup, before the flow's first bump, would otherwise misread as dead."""
    flow_run_id = _new_flow_run()
    run = add_run(db, run_id=flow_run_id, status=RunStatus.QUEUED)
    run.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
    db.commit()
    dispatched = _record_dispatches(monkeypatch)
    await _set_state(flow_run_id, StateType.RUNNING)  # stamps a fresh start_time

    callbacks = await reconcile.reconcile_runs()

    assert callbacks == []
    assert dispatched == []  # never probed, so never routed to adoption either
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.QUEUED
        assert row.status_reason is None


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

    callbacks = await reconcile.sweep_stuck_runs()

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


async def test_queue_age_sweep_leaves_a_once_heartbeating_stale_row_to_the_probe(
    app_factory,
) -> None:
    """A QUEUED row that heartbeated (its flow started, waiting on a lock or VM
    slot) and went stale is rule 1's probe business, not the queue-age sweep's:
    only a row whose flow never started has no heartbeat."""
    app_factory(run_max_queue_age=5, run_max_duration=100_000)
    flow_run_id = _new_flow_run()
    with new_session() as db:
        run = add_run(db, run_id=flow_run_id, status=RunStatus.QUEUED)
        now = datetime.now(UTC).replace(tzinfo=None)
        run.created_at = now - timedelta(seconds=10)
        run.heartbeat_at = now - timedelta(seconds=600)
        db.commit()
        run_id = run.id

    callbacks = await reconcile.sweep_stuck_runs()

    assert callbacks == []
    with new_session() as fresh:
        row = fresh.get(Run, run_id)
        assert row.status == RunStatus.QUEUED
        assert row.status_reason is None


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

    callbacks = await reconcile.sweep_stuck_runs()

    assert callbacks == []
    with new_session() as fresh:
        row = fresh.get(Run, queued_id)
        assert row.status == RunStatus.QUEUED
        assert row.status_reason is None


async def test_reconcile_queued_row_past_cap_with_own_fresh_heartbeat_is_not_failed(
    app_factory,
) -> None:
    """The row's own heartbeat is proof enough on its own, without needing
    another run's heartbeat or a live Prefect RUNNING state to back it up."""
    app_factory(run_max_queue_age=5, run_max_duration=100_000)
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.SCHEDULED)
    with new_session() as db:
        run = add_run(db, run_id=flow_run_id, status=RunStatus.QUEUED)
        now = datetime.now(UTC).replace(tzinfo=None)
        run.created_at = now - timedelta(seconds=10)
        run.heartbeat_at = now
        db.commit()
        run_id = run.id

    callbacks = await reconcile.sweep_stuck_runs()

    assert callbacks == []
    with new_session() as fresh:
        row = fresh.get(Run, run_id)
        assert row.status == RunStatus.QUEUED
        assert row.status_reason is None


async def test_reconcile_fresh_heartbeat_queued_row_keeps_another_queued_row_alive(
    app_factory,
) -> None:
    """`_worker_alive` counts a fresh-heartbeat row of any non-terminal
    status now, not just RUNNING — a QUEUED row waiting on the project lock
    heartbeats too, and that alone is proof a worker is out there."""
    app_factory(run_max_queue_age=5, run_max_duration=100_000)
    alive_flow_run_id = _new_flow_run()
    stuck_flow_run_id = _new_flow_run()
    with new_session() as db:
        alive = add_run(db, run_id=alive_flow_run_id, status=RunStatus.QUEUED)
        alive.heartbeat_at = datetime.now(UTC).replace(tzinfo=None)
        stuck = add_run(db, run_id=stuck_flow_run_id, status=RunStatus.QUEUED)
        stuck.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(
            seconds=10
        )
        db.commit()
        stuck_id = stuck.id

    callbacks = await reconcile.sweep_stuck_runs()

    assert callbacks == []
    with new_session() as fresh:
        row = fresh.get(Run, stuck_id)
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

    callbacks = [
        *await reconcile.reconcile_runs(),
        *await reconcile.sweep_stuck_runs(),
    ]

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

    callbacks = await reconcile.sweep_stuck_runs()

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

    callbacks = await reconcile.sweep_stuck_runs()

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

    assert await reconcile.sweep_stuck_runs() == []  # stale: not the sweep's row
    callbacks = await reconcile.reconcile_runs()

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

    first = await reconcile.sweep_stuck_runs()
    second = await reconcile.sweep_stuck_runs()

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
    real_cancel = reconcile.cancel_prefect_run

    async def _flaky(flow_run_id: uuid.UUID) -> None:
        cancelled.append(flow_run_id)
        if flow_run_id == id_a:
            msg = "prefect unreachable"
            raise RuntimeError(msg)
        await real_cancel(flow_run_id)

    monkeypatch.setattr(reconcile, "cancel_prefect_run", _flaky)

    callbacks = await reconcile.sweep_stuck_runs()

    assert {cb.payload["run_id"] for cb in callbacks} == {str(id_a), str(id_b)}
    assert set(cancelled) == {id_a, id_b}


# --- the claimed pass: a lease on next_check_at -------------------------------


async def test_reconcile_skips_a_row_another_pass_has_leased(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.COMPLETED)
    run = add_run(db, run_id=flow_run_id, status=RunStatus.RUNNING)
    run.next_check_at = utcnow() + timedelta(seconds=60)
    db.commit()

    await reconcile.reconcile_runs()

    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.RUNNING


async def test_reconcile_restamps_its_rows_half_an_interval_out(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_module.settings, "run_sync_interval", 10.0)
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.RUNNING)
    run = add_run(db, run_id=flow_run_id, status=RunStatus.RUNNING)
    run.heartbeat_at = utcnow()
    db.commit()

    await reconcile.reconcile_runs()

    with new_session() as fresh:
        wait = fresh.get(Run, run.id).next_check_at - utcnow()
    assert timedelta(seconds=2) < wait <= timedelta(seconds=5.5)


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

    monkeypatch.setattr(reconcile, "dispatch_adoption", _dispatch)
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

    callbacks = await reconcile.reconcile_runs()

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


async def test_reconcile_adoption_renews_lease_before_dispatch(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The candidate's stored lease is renewed before adoption is dispatched,
    so the resumed flow gets a full lease window. A False renewal (the lease
    already lapsed) still lets dispatch proceed — dispatch_adoption's own
    fallback acquires a fresh one."""
    project, backend = add_project_and_backend(db)
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.RUNNING)
    run = add_run(db, run_id=flow_run_id, project_id=project.id, backend_id=backend.id)
    run.heartbeat_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
    lease_id = uuid.uuid4()
    run.concurrency_lease_id = lease_id
    db.commit()
    install_fake_backend(
        monkeypatch,
        FakeComputeBackend([JobStatusResponse(job_id="x", state="running")]),
    )
    calls: list[str] = []

    def _renew(lid: uuid.UUID) -> bool:
        assert lid == lease_id
        calls.append("renew")
        return False

    async def _dispatch(run_id: uuid.UUID) -> None:
        assert run_id == run.id
        calls.append("dispatch")

    monkeypatch.setattr(reconcile, "renew_lease", _renew)
    monkeypatch.setattr(reconcile, "dispatch_adoption", _dispatch)

    callbacks = await reconcile.reconcile_runs()

    assert callbacks == []
    assert calls == ["renew", "dispatch"]


async def test_reconcile_adoption_dispatches_even_when_renew_lease_raises(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `renew_lease` failure (any error besides the lease being gone) is
    only logged at WARNING. Adoption is still dispatched, the same as a
    clean `False` renewal: `dispatch_adoption`'s own fallback acquires a
    fresh lease either way when the stored one could not be renewed."""
    project, backend = add_project_and_backend(db)
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.RUNNING)
    run = add_run(db, run_id=flow_run_id, project_id=project.id, backend_id=backend.id)
    run.heartbeat_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
    lease_id = uuid.uuid4()
    run.concurrency_lease_id = lease_id
    db.commit()
    install_fake_backend(
        monkeypatch,
        FakeComputeBackend([JobStatusResponse(job_id="x", state="running")]),
    )
    calls: list[str] = []

    def _renew(lid: uuid.UUID) -> bool:
        assert lid == lease_id
        calls.append("renew")
        msg = "prefect api unreachable"
        raise RuntimeError(msg)

    async def _dispatch(run_id: uuid.UUID) -> None:
        assert run_id == run.id
        calls.append("dispatch")

    monkeypatch.setattr(reconcile, "renew_lease", _renew)
    monkeypatch.setattr(reconcile, "dispatch_adoption", _dispatch)

    callbacks = await reconcile.reconcile_runs()

    assert callbacks == []
    assert calls == ["renew", "dispatch"]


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

    callbacks = await reconcile.reconcile_runs()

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

    callbacks = await reconcile.reconcile_runs()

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
    """A probe failing transiently (a backend still booting after the very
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

    callbacks = await reconcile.reconcile_runs()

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

    callbacks = await reconcile.reconcile_runs()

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

    await reconcile.reconcile_runs()

    assert dispatched == []
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.CRASHED
        assert row.status_reason == REASON_RECORD_LOST


async def test_reconcile_missing_flow_run_queued_row_with_fresh_heartbeat_is_left_alone(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The QUEUED counterpart to the RUNNING case above: a missing flow run
    past the lag on a QUEUED row whose heartbeat is fresh is exactly "an
    adoption flow is monitoring a live job under its own flow-run id, and
    this row is still waiting on its project's lock or a VM slot", left
    untouched, not forced CRASHED with no probe."""
    project, backend = add_project_and_backend(db)
    run = add_run(
        db, status=RunStatus.QUEUED, project_id=project.id, backend_id=backend.id
    )
    run.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
    run.heartbeat_at = datetime.now(UTC).replace(tzinfo=None)
    db.commit()
    dispatched = _record_dispatches(monkeypatch)

    callbacks = await reconcile.reconcile_runs()

    assert callbacks == []
    assert dispatched == []
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.QUEUED
        assert row.status_reason is None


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

    monkeypatch.setattr(reconcile, "dispatch_adoption", _boom)

    callbacks = await reconcile.reconcile_runs()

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
    fake = install_fake_backend(monkeypatch, _SettlesRowThenRaises(run.id))
    dispatched = _record_dispatches(monkeypatch)

    callbacks = await reconcile.reconcile_runs()

    assert callbacks == []
    assert dispatched == []
    assert fake.cancelled == []
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.COMPLETED
        assert row.status_reason is None


# --- callbacks ----------------------------------------------------------


async def test_reconcile_fires_callback_once_on_fresh_terminal(db: Session) -> None:
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.COMPLETED)
    run = add_run(db, run_id=flow_run_id, callback_url="http://listener.invalid/hook")

    first = await reconcile.reconcile_runs()
    second = await reconcile.reconcile_runs()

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

    callbacks = await reconcile.reconcile_runs()

    assert callbacks == []
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.COMPLETED


async def test_reconcile_no_non_terminal_runs_returns_empty(db: Session) -> None:
    add_run(db, status=RunStatus.COMPLETED)

    callbacks = await reconcile.reconcile_runs()

    assert callbacks == []


# --- batching and the select/write race -------------------------------------


async def test_reconcile_batches_flow_run_queries_past_the_page_cap(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page cap smaller than the id count must not silently drop the tail
    into "missing" and falsely mark it CRASHED; chunking must cover every id.

    A terminal state proves each id's flow run was actually fetched: a row a
    chunking bug dropped would read as "missing" instead (a fresh row is
    still within the submit-visibility lag, so it would stay QUEUED rather
    than reach the forced-CRASHED path), distinguishable from COMPLETED here
    — unlike RUNNING, which the forward step now blocks on a QUEUED row
    regardless of whether its flow run was actually read.
    """
    monkeypatch.setattr(reconcile, "_FLOW_RUN_QUERY_BATCH", 2)
    runs = []
    for _ in range(5):
        flow_run_id = _new_flow_run()
        await _set_state(flow_run_id, StateType.COMPLETED)
        runs.append(add_run(db, run_id=flow_run_id, status=RunStatus.QUEUED))

    await reconcile.reconcile_runs()

    with new_session() as fresh:
        for run in runs:
            assert fresh.get(Run, run.id).status == RunStatus.COMPLETED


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

    real_select = reconcile._claim_due_ids

    def _select_then_settle() -> list[uuid.UUID]:
        ids = real_select()
        # Simulates the owning flow winning the race: it settles the row with
        # its own real terminal status right after the poller's select ran.
        with new_session() as fresh:
            row = fresh.get(Run, run.id)
            row.status = RunStatus.COMPLETED
            fresh.commit()
        return ids

    monkeypatch.setattr(reconcile, "_claim_due_ids", _select_then_settle)

    callbacks = await reconcile.reconcile_runs()

    assert callbacks == []
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.COMPLETED


# --- forced terminals settle through the guard and stop the job --------------


async def _timed_out_run(
    db: Session, *, backend_type: BackendType = BackendType.SLURM_SSH
) -> tuple[Run, uuid.UUID]:
    """A RUNNING row past the duration cap with a fresh heartbeat, a project,
    a backend row and a stored lease. Returns the row and its lease id."""
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}")
    backend = ComputeBackendRow(
        name=f"b-{uuid.uuid4().hex[:6]}", type=backend_type, is_active=True
    )
    db.add_all([project, backend])
    db.commit()
    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.RUNNING)
    run = add_run(
        db,
        run_id=flow_run_id,
        callback_url="http://listener.invalid/hook",
        project_id=project.id,
        backend_id=backend.id,
    )
    now = datetime.now(UTC).replace(tzinfo=None)
    run.started_at = now - timedelta(seconds=10)
    run.heartbeat_at = now
    lease_id = uuid.uuid4()
    run.concurrency_lease_id = lease_id
    db.commit()
    return run, lease_id


async def test_reconcile_race_with_a_cancel_leaves_the_row_cancelled(
    app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancel commits between the sweep's select and its write: the guard
    loses, so no callback, no job stop and no Prefect cancel."""
    app_factory(run_max_queue_age=100_000, run_max_duration=5)
    with new_session() as db:
        run, _ = await _timed_out_run(db)
        run_id = run.id
    fake = install_fake_backend(monkeypatch, FakeComputeBackend([]))
    real = reconcile.transition

    def _cancel_then_transition(*args, **kwargs):
        with new_session() as other:
            row = other.get(Run, run_id)
            row.status = RunStatus.CANCELLED
            row.completed_at = utcnow()
            other.commit()
        return real(*args, **kwargs)

    monkeypatch.setattr(reconcile, "transition", _cancel_then_transition)

    callbacks = await reconcile.sweep_stuck_runs()

    assert callbacks == []
    assert fake.cancelled == []
    with new_session() as fresh:
        row = fresh.get(Run, run_id)
        assert row.status == RunStatus.CANCELLED
        assert row.status_reason is None
    async with get_client() as client:
        flow_run = await client.read_flow_run(run_id)
    assert flow_run.state_type is StateType.RUNNING


async def test_reconcile_duration_timeout_stops_the_job_and_keeps_the_lease(
    app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_factory(run_max_queue_age=100_000, run_max_duration=5)
    with new_session() as db:
        run, _ = await _timed_out_run(db)
        run_id = run.id
    fake = install_fake_backend(monkeypatch, FakeComputeBackend([]))
    released: list[uuid.UUID] = []
    monkeypatch.setattr(reconcile, "release_lease", released.append)

    callbacks = await reconcile.sweep_stuck_runs()

    assert len(callbacks) == 1
    assert fake.cancelled == [str(run_id)]
    assert released == []
    with new_session() as fresh:
        assert fresh.get(Run, run_id).status == RunStatus.FAILED


async def test_reconcile_prefect_reported_crashed_stops_the_job_and_releases(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, lease_id = await _timed_out_run(db)
    await _set_state(run.id, StateType.CRASHED)
    fake = install_fake_backend(monkeypatch, FakeComputeBackend([]))
    released: list[uuid.UUID] = []
    monkeypatch.setattr(reconcile, "release_lease", released.append)

    callbacks = await reconcile.reconcile_runs()

    assert [cb.payload["status"] for cb in callbacks] == ["CRASHED"]
    assert fake.cancelled == [str(run.id)]
    assert released == [lease_id]


async def test_reconcile_worker_lost_stops_the_job_and_releases(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, lease_id = await _timed_out_run(db)
    run.heartbeat_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
    db.commit()
    fake = install_fake_backend(
        monkeypatch, FakeComputeBackend([JobNotFoundError(404, "gone")])
    )
    released: list[uuid.UUID] = []
    monkeypatch.setattr(reconcile, "release_lease", released.append)

    callbacks = await reconcile.reconcile_runs()

    assert [cb.payload["status"] for cb in callbacks] == ["CRASHED"]
    assert fake.cancelled == [str(run.id)]
    assert released == [lease_id]
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status_reason == REASON_WORKER_LOST


async def test_reconcile_local_sentinel_in_server_mode_never_gets_a_cancel(
    app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_factory(run_max_queue_age=100_000, run_max_duration=5)
    monkeypatch.setattr(settings_module.settings, "mode", "server")
    with new_session() as db:
        timed_out, _ = await _timed_out_run(db, backend_type=BackendType.LOCAL)
        crashed, _ = await _timed_out_run(db, backend_type=BackendType.LOCAL)
        lost, _ = await _timed_out_run(db, backend_type=BackendType.LOCAL)
        lost.heartbeat_at = utcnow() - timedelta(seconds=200)
        db.commit()
        crashed_id = crashed.id
        crashed.started_at = None  # only Prefect's own CRASHED applies
        db.commit()
        ids = [timed_out.id, crashed_id, lost.id]
    await _set_state(crashed_id, StateType.CRASHED)
    fake = install_fake_backend(
        monkeypatch, FakeComputeBackend([JobNotFoundError(404, "gone")])
    )
    monkeypatch.setattr(reconcile, "release_lease", lambda _lease: None)

    callbacks = [
        *await reconcile.reconcile_runs(),
        *await reconcile.sweep_stuck_runs(),
    ]

    assert len(callbacks) == 3
    assert fake.cancelled == []
    with new_session() as fresh:
        for run_id in ids:
            assert fresh.get(Run, run_id).status in {
                RunStatus.FAILED,
                RunStatus.CRASHED,
            }


async def test_reconcile_no_worker_and_record_lost_never_cancel_the_job(
    app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_factory(run_max_queue_age=5, run_max_duration=100_000)
    fake = install_fake_backend(monkeypatch, FakeComputeBackend([]))
    released: list[uuid.UUID] = []
    monkeypatch.setattr(reconcile, "release_lease", released.append)
    no_worker_lease, lost_lease = uuid.uuid4(), uuid.uuid4()
    with new_session() as db:
        project, backend = add_project_and_backend(db)
        old = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
        no_worker = add_run(
            db,
            run_id=_new_flow_run(),
            status=RunStatus.QUEUED,
            project_id=project.id,
            backend_id=backend.id,
        )
        no_worker.created_at = old
        no_worker.concurrency_lease_id = no_worker_lease
        lost = add_run(
            db,
            status=RunStatus.QUEUED,
            project_id=project.id,
            backend_id=backend.id,
        )  # no flow run at all
        lost.created_at = old
        lost.concurrency_lease_id = lost_lease
        db.commit()
        no_worker_id, lost_id = no_worker.id, lost.id

    await reconcile.reconcile_runs()
    await reconcile.sweep_stuck_runs()

    assert fake.cancelled == []
    assert set(released) == {no_worker_lease, lost_lease}
    with new_session() as fresh:
        no_worker_row = fresh.get(Run, no_worker_id)
        lost_row = fresh.get(Run, lost_id)
        assert no_worker_row.status_reason == REASON_NO_WORKER
        assert lost_row.status_reason == REASON_RECORD_LOST
        assert no_worker_row.started_at is None
        assert lost_row.started_at is None
    async with get_client() as client:
        flow_run = await client.read_flow_run(no_worker_id)
    assert flow_run.state_type in (StateType.CANCELLING, StateType.CANCELLED)


async def test_reconcile_no_worker_loses_to_a_launch_that_started_the_run(
    app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The flow's launch commits RUNNING between select and write: the NO_WORKER
    write loses, the row stays RUNNING, its lease stays held, no callback."""
    app_factory(run_max_queue_age=5, run_max_duration=100_000)
    install_fake_backend(monkeypatch, FakeComputeBackend([]))
    released: list[uuid.UUID] = []
    monkeypatch.setattr(reconcile, "release_lease", released.append)
    lease_id = uuid.uuid4()
    with new_session() as db:
        run = add_run(
            db,
            run_id=_new_flow_run(),
            status=RunStatus.QUEUED,
            callback_url="http://listener.invalid/hook",
        )
        run.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=200)
        run.concurrency_lease_id = lease_id
        db.commit()
        run_id = run.id
    real = reconcile.transition

    def _start_then_transition(*args, **kwargs):
        with new_session() as other:
            row = other.get(Run, run_id)
            row.status = RunStatus.RUNNING
            other.commit()
        return real(*args, **kwargs)

    monkeypatch.setattr(reconcile, "transition", _start_then_transition)

    callbacks = await reconcile.sweep_stuck_runs()

    assert callbacks == []
    assert released == []
    with new_session() as fresh:
        row = fresh.get(Run, run_id)
        assert row.status == RunStatus.RUNNING
        assert row.status_reason is None
        assert row.concurrency_lease_id == lease_id
    async with get_client() as client:
        flow_run = await client.read_flow_run(run_id)
    assert flow_run.state_type not in (StateType.CANCELLING, StateType.CANCELLED)


async def test_reconcile_stop_failure_for_one_id_does_not_drop_the_others(
    app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_factory(run_max_queue_age=100_000, run_max_duration=5)
    with new_session() as db:
        run_a, _ = await _timed_out_run(db)
        run_b, _ = await _timed_out_run(db)
        id_a, id_b = run_a.id, run_b.id
    stopped: list[uuid.UUID] = []

    def _flaky_stop(run_id: uuid.UUID) -> None:
        stopped.append(run_id)
        if run_id == id_a:
            msg = "backend unreachable"
            raise RuntimeError(msg)

    monkeypatch.setattr(reconcile, "stop_job", _flaky_stop)

    callbacks = await reconcile.sweep_stuck_runs()

    assert {cb.payload["run_id"] for cb in callbacks} == {str(id_a), str(id_b)}
    assert set(stopped) == {id_a, id_b}


# --- lifespan wiring ---------------------------------------------------------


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


def test_lifespan_refuses_to_boot_when_run_vm_limits_cannot_be_created(
    app_factory,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
    tmp_path: Path,
) -> None:
    """`ensure_run_limits` raising during the lifespan (server mode, a
    configured backend) must stop the app from ever serving, the same
    `RuntimeError` idiom the rate-limit storage and spawner-mismatch checks
    already use. Server mode's own boot dependencies (Redis for sessions,
    real backend HTTP health) are faked out, since only the run-VM-limits
    gate is under test here.
    """
    backends_path = tmp_path / "backends.yaml"
    backends_path.write_text(
        "backends:\n"
        "  - name: fake\n"
        "    type: slurm-ssh\n"
        "    host: cluster.invalid\n"
        "    user: runner\n"
        "    key_path: /keys/id_ed25519\n"
        "    known_hosts: /keys/known_hosts\n"
        "    remote_root: /scratch/pypsa-app\n"
    )
    app_factory(
        mode="server",
        redis_url="redis://localhost:6379/0",
        ratelimit_enabled=False,
        backends_file=str(backends_path),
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

    monkeypatch.setattr(main_module, "ensure_run_limits", _raise)

    app = create_app(settings_module.settings)
    with (
        pytest.raises(RuntimeError, match="Prefect API unreachable"),
        TestClient(app),
    ):
        pass


def test_lifespan_server_boot_with_a_backends_file_registers_the_slurm_ssh_backend(
    app_factory,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
    tmp_path: Path,
) -> None:
    """A one-entry BACKENDS_FILE syncs into a single slurm-ssh row, and the
    registry the lifespan builds carries exactly that row."""
    backends_path = tmp_path / "backends.yaml"
    backends_path.write_text(
        "backends:\n"
        "  - name: cluster\n"
        "    type: slurm-ssh\n"
        "    host: cluster.invalid\n"
        "    user: runner\n"
        "    key_path: /keys/id_ed25519\n"
        "    known_hosts: /keys/known_hosts\n"
        "    remote_root: /scratch/pypsa-app\n"
    )
    app_factory(
        mode="server",
        redis_url="redis://localhost:6379/0",
        ratelimit_enabled=False,
        backends_file=str(backends_path),
    )
    monkeypatch.setattr(
        main_module,
        "get_cache_service",
        lambda: SimpleNamespace(ping=lambda: True),
    )
    install_fake_backend(monkeypatch, FakeComputeBackend())

    async def _noop_run_limits(**_kwargs: object) -> None:
        return None

    monkeypatch.setattr(main_module, "ensure_run_limits", _noop_run_limits)

    app = create_app(settings_module.settings)
    with TestClient(app):
        backends = app.state.backend_registry.all_backends()
        assert len(backends) == 1
        [backend_id] = backends
        assert app.state.backend_registry.get_name(backend_id) == "cluster"

    with new_session() as db:
        row = db.scalars(
            select(ComputeBackendRow).where(ComputeBackendRow.name == "cluster")
        ).one()
        assert row.type == BackendType.SLURM_SSH
        assert row.is_active is True


def test_lifespan_server_boot_with_no_backends_file_deactivates_stale_rows(
    app_factory,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """No BACKENDS_FILE on disk still calls `sync_backends(db, [])`, so a row
    from a previous boot's file deactivates instead of lingering active, and
    the registry ends up empty."""
    app_factory(
        mode="server",
        redis_url="redis://localhost:6379/0",
        ratelimit_enabled=False,
    )
    with new_session() as db:
        db.add(ComputeBackendRow(name="stale", type=BackendType.SLURM_SSH))
        db.commit()
    monkeypatch.setattr(
        main_module,
        "get_cache_service",
        lambda: SimpleNamespace(ping=lambda: True),
    )

    app = create_app(settings_module.settings)
    with caplog.at_level(logging.INFO, logger=main_module.__name__), TestClient(app):
        assert app.state.backend_registry.all_backends() == {}
    assert "No compute backends configured" in caplog.text

    with new_session() as db:
        row = db.scalars(
            select(ComputeBackendRow).where(ComputeBackendRow.name == "stale")
        ).one()
        assert row.is_active is False


def test_lifespan_local_boot_with_a_backends_file_registers_sentinel_and_slurm_ssh(
    app_factory,
    tmp_path: Path,
) -> None:
    """Local mode's sentinel and a file-configured slurm-ssh backend are not
    mutually exclusive, both land in the registry."""
    backends_path = tmp_path / "backends.yaml"
    backends_path.write_text(
        "backends:\n"
        "  - name: cluster\n"
        "    type: slurm-ssh\n"
        "    host: cluster.invalid\n"
        "    user: runner\n"
        "    key_path: /keys/id_ed25519\n"
        "    known_hosts: /keys/known_hosts\n"
        "    remote_root: /scratch/pypsa-app\n"
    )
    app_factory(backends_file=str(backends_path))

    app = create_app(settings_module.settings)
    with TestClient(app):
        names = {
            app.state.backend_registry.get_name(backend_id)
            for backend_id in app.state.backend_registry.all_backends()
        }
    assert names == {"local", "cluster"}


def test_lifespan_server_boot_with_run_runtime_registers_the_local_sentinel(
    app_factory,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
) -> None:
    """A configured RUN_RUNTIME (not a backends file) is enough to register
    the `local` sentinel in server mode too, mirroring local mode: the
    worker executes those runs directly on its own host, no separate
    run container needed."""
    app_factory(
        mode="server",
        redis_url="redis://localhost:6379/0",
        ratelimit_enabled=False,
        run_runtime="unsafe-process",
    )
    monkeypatch.setattr(
        main_module,
        "get_cache_service",
        lambda: SimpleNamespace(ping=lambda: True),
    )

    async def _noop_run_limits(**_kwargs: object) -> None:
        return None

    monkeypatch.setattr(main_module, "ensure_run_limits", _noop_run_limits)

    app = create_app(settings_module.settings)
    with TestClient(app):
        names = {
            app.state.backend_registry.get_name(backend_id)
            for backend_id in app.state.backend_registry.all_backends()
        }
    assert names == {LOCAL_BACKEND_NAME}

    with new_session() as db:
        row = db.scalars(
            select(ComputeBackendRow).where(
                ComputeBackendRow.name == LOCAL_BACKEND_NAME
            )
        ).one()
        assert row.type == BackendType.LOCAL
        assert row.is_active is True


def test_lifespan_server_boot_deactivates_the_local_sentinel_once_run_runtime_disabled(
    app_factory,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
) -> None:
    """Turning RUN_RUNTIME off retires the sentinel row through the same
    absent-name deactivation a removed backends-file entry gets."""
    app_factory(
        mode="server",
        redis_url="redis://localhost:6379/0",
        ratelimit_enabled=False,
        run_runtime="unsafe-process",
    )
    monkeypatch.setattr(
        main_module,
        "get_cache_service",
        lambda: SimpleNamespace(ping=lambda: True),
    )

    async def _noop_run_limits(**_kwargs: object) -> None:
        return None

    monkeypatch.setattr(main_module, "ensure_run_limits", _noop_run_limits)

    with TestClient(create_app(settings_module.settings)):
        pass

    monkeypatch.setattr(settings_module.settings, "run_runtime", "disabled")

    with TestClient(create_app(settings_module.settings)):
        pass

    with new_session() as db:
        row = db.scalars(
            select(ComputeBackendRow).where(
                ComputeBackendRow.name == LOCAL_BACKEND_NAME
            )
        ).one()
        assert row.is_active is False


def test_lifespan_local_boot_with_a_malformed_backends_file_refuses_to_boot(
    app_factory,
    tmp_path: Path,
) -> None:
    """A malformed BACKENDS_FILE fails boot the same way a bad setting does,
    local mode included even though its own sentinel needs no file at all."""
    backends_path = tmp_path / "backends.yaml"
    backends_path.write_text("not-a-backends-document: true\n")
    app_factory(backends_file=str(backends_path))

    app = create_app(settings_module.settings)
    with pytest.raises(BackendsFileError, match="backends"), TestClient(app):
        pass


def test_lifespan_server_boot_with_an_explicit_missing_backends_file_refuses_to_boot(
    app_factory,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
    tmp_path: Path,
) -> None:
    """An explicitly configured BACKENDS_FILE that does not exist on disk
    must fail boot rather than silently run with no backends. Unlike the
    default path (unset setting), a caller who names a path this way
    almost certainly typoed it or forgot to mount it."""
    missing_path = tmp_path / "does-not-exist.yaml"
    app_factory(
        mode="server",
        redis_url="redis://localhost:6379/0",
        ratelimit_enabled=False,
        backends_file=str(missing_path),
    )
    monkeypatch.setattr(
        main_module,
        "get_cache_service",
        lambda: SimpleNamespace(ping=lambda: True),
    )

    app = create_app(settings_module.settings)
    with pytest.raises(BackendsFileError, match=str(missing_path)), TestClient(app):
        pass
