"""Unit tests for the Prefect-state reconciliation poller.

reconcile_runs reads a batch of real Prefect flow runs (seeded through the
session's Prefect test harness, forced into whatever state a test needs) and
reconciles the matching Run rows against them. run_reconcile_loop wraps that
plus the agent-resume sweep it carries over from the sync loop it replaces;
that loop is driven directly rather than through the real `while True` by
making its `asyncio.sleep` raise after one iteration.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from prefect import flow
from prefect.client.orchestration import get_client
from prefect.client.schemas.objects import StateType
from prefect.states import State
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentSession, Run, RunStatus, User, UserRole
from pypsa_app.backend.services import agent_resume as resume_module
from pypsa_app.backend.services import run_reconcile
from pypsa_app.backend.services.callback import PendingCallback


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


@flow(name="test-reconcile-noop")
def _noop_flow() -> None:
    """Never actually run; only its flow-run id and state matter here."""


def _new_flow_run() -> uuid.UUID:
    """Register a fresh flow run, so its id can be a Run's id."""
    with get_client(sync_client=True) as client:
        flow_run = client.create_flow_run(_noop_flow)
    return flow_run.id


async def _set_state(flow_run_id: uuid.UUID, state_type: StateType) -> None:
    """Force a flow run straight to ``state_type``, bypassing orchestration."""
    async with get_client() as client:
        await client.set_flow_run_state(flow_run_id, State(type=state_type), force=True)


def add_user(db: Session) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=UserRole.USER)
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
) -> Run:
    owner = add_user(db)
    run = Run(
        id=run_id or uuid.uuid4(),
        user_id=owner.id,
        workflow="pypsa-eur",
        status=status,
        callback_url=callback_url,
        agent_session_id=agent_session_id,
    )
    db.add(run)
    db.commit()
    return run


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
    run = add_run(db, callback_url="http://listener.invalid/hook")
    run.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=120)
    db.commit()

    callbacks = await run_reconcile.reconcile_runs()

    assert len(callbacks) == 1
    assert callbacks[0].payload == {"run_id": str(run.id), "status": "CRASHED"}
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.CRASHED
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
        assert fresh.get(Run, run.id).status == RunStatus.CRASHED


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
        assert row.completed_at is not None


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


# --- run_reconcile_loop: reconcile + agent-resume sweep ---------------------


async def test_run_reconcile_loop_resumes_a_settled_agent_run(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loop keeps the sync loop's agent-resume block: once reconcile_runs
    settles a linked run, the same iteration claims and resumes it."""
    user = add_user(db)
    session = AgentSession(user_id=user.id)
    db.add(session)
    db.commit()

    flow_run_id = _new_flow_run()
    await _set_state(flow_run_id, StateType.COMPLETED)
    run = Run(
        id=flow_run_id,
        user_id=user.id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
        agent_session_id=session.id,
    )
    db.add(run)
    db.commit()

    turn_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        resume_module, "start_turn", lambda **kwargs: turn_calls.append(kwargs)
    )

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
        await run_reconcile.run_reconcile_loop(interval=0)

    # The resume runs as a fire-and-forget task created just before the
    # loop's cancelling sleep; give it a chance to actually finish.
    await asyncio.gather(*run_reconcile._background_tasks, return_exceptions=True)

    assert len(turn_calls) == 1
    assert turn_calls[0]["session_id"] == session.id
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.COMPLETED
        assert row.agent_resumed is True
