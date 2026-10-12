"""Two api instances tick one database: no duplicate side effects.

Two simulated instances (``as_instance``) run full tick passes concurrently over
one DB, sqlite and postgres alike. Prefect, the adoption dispatch, lease
renewal, job control, the callback sender and the resume turn are patched to
recorders, so each test counts the side effects the passes would have fired.
"""

from __future__ import annotations

import asyncio
import uuid
from collections import Counter
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select, update

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.claims import SweepLock, db_now, try_advisory_xact_lock
from pypsa_app.backend.database import new_session
from pypsa_app.backend.liveness import STALE_AFTER, as_instance
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    Instance,
    MessageStatus,
    MonitorKind,
    MonitorState,
    Run,
    RunJob,
    RunJobStatus,
    RunStatus,
)
from pypsa_app.backend.services.agent.status import TURN_STALE_AFTER
from pypsa_app.backend.services.agent.turn_log import MemoryTurnLog, TurnLog
from pypsa_app.backend.services.runs import reconcile
from pypsa_app.backend.services.runs.status import REASON_TIMED_OUT
from pypsa_app.backend.tasks import tick
from tests.helpers.agent_monitors import add_run, add_session
from tests.helpers.users import add_project, add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.agent.monitors import Delivery
    from pypsa_app.backend.services.runs.callback import PendingCallback

_HOOK = "http://listener.invalid/hook"


class _Recorder:
    """Every side effect the passes would have fired."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.dispatched: list[uuid.UUID] = []
        self.renewed: list[uuid.UUID] = []
        self.callbacks: list[PendingCallback] = []
        self.cancelled: list[uuid.UUID] = []
        self.stopped: list[uuid.UUID] = []
        self.deliveries: list[Delivery] = []
        self.tasks: list[asyncio.Task[Any]] = []

        async def _no_flow_runs(_ids: list[uuid.UUID]) -> dict[uuid.UUID, Any]:
            return {}

        async def _dispatch(run_id: uuid.UUID) -> None:
            self.dispatched.append(run_id)

        def _renew(lease_id: uuid.UUID) -> bool:
            self.renewed.append(lease_id)
            return True

        async def _cancel(run_id: uuid.UUID) -> None:
            self.cancelled.append(run_id)

        async def _send(pending: PendingCallback) -> None:
            self.callbacks.append(pending)

        async def _resume(delivery: Delivery, _log: TurnLog) -> None:
            self.deliveries.append(delivery)

        monkeypatch.setattr(reconcile, "_read_flow_runs", _no_flow_runs)
        # Every worker-lost candidate probes as adoptable.
        monkeypatch.setattr(
            reconcile, "_probe_candidates", lambda candidates: (candidates, [])
        )
        monkeypatch.setattr(reconcile, "dispatch_adoption", _dispatch)
        monkeypatch.setattr(reconcile, "renew_lease", _renew)
        monkeypatch.setattr(reconcile, "cancel_prefect_run", _cancel)
        monkeypatch.setattr(reconcile, "stop_job", self.stopped.append)
        monkeypatch.setattr(reconcile, "release_lease", lambda _lease: None)
        monkeypatch.setattr(tick, "send_async", _send)
        monkeypatch.setattr(tick, "start_resume_turn", _resume)

    async def tick(self, instances: tuple[uuid.UUID, ...]) -> list[tick.TickHealth]:
        """One full tick pass per instance, all started together."""
        healths = [tick.TickHealth() for _ in instances]

        async def _pass(instance_id: uuid.UUID, health: tick.TickHealth) -> None:
            with as_instance(instance_id):
                await tick.tick_once(health, MemoryTurnLog(), self.tasks.append)

        await asyncio.gather(
            *(_pass(i, h) for i, h in zip(instances, healths, strict=True))
        )
        await asyncio.gather(*self.tasks)
        self.tasks.clear()
        return healths


def _instance(heartbeat_age: timedelta) -> uuid.UUID:
    instance_id = uuid.uuid4()
    with new_session() as db:
        db.add(
            Instance(
                id=instance_id,
                started_at=db_now(),
                heartbeat_at=db_now(-heartbeat_age),
                hostname="h",
                pid=1,
            )
        )
        db.commit()
    return instance_id


def _live() -> uuid.UUID:
    return _instance(timedelta(seconds=1))


def _naive_now(db: Session) -> Any:
    return db.execute(select(db_now())).scalar_one()


def _running(db: Session, project: Any, *, age: dict[str, int], **extra: Any) -> Run:
    """A RUNNING row whose named timestamps lie ``age`` seconds in the past."""
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    now = _naive_now(db)
    for column, seconds in age.items():
        setattr(run, column, now - timedelta(seconds=seconds))
    for column, value in extra.items():
        setattr(run, column, value)
    db.commit()
    return run


def test_reconcile_and_sweep_claims_are_not_taken_twice(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_module.settings, "run_max_duration", 60)
    rec = _Recorder(monkeypatch)
    user = add_user(engine_db)
    project = add_project(engine_db, user)

    lost = [
        _running(
            engine_db,
            project,
            age={"created_at": 3600, "heartbeat_at": 600},
            concurrency_lease_id=uuid.uuid4(),
        )
        for _ in range(3)
    ]
    timed_out = [
        _running(
            engine_db,
            project,
            age={"created_at": 3600, "started_at": 3600, "heartbeat_at": 1},
            callback_url=_HOOK,
        )
        for _ in range(2)
    ]
    watched = _running(engine_db, project, age={"started_at": 1, "heartbeat_at": 1})
    engine_db.add(
        RunJob(
            run_id=watched.id,
            snakemake_job_id=1,
            rule="r",
            status=RunJobStatus.FAILED,
            finished_at=_naive_now(engine_db),
        )
    )
    early = add_session(engine_db, user, project)
    engine_db.add(
        AgentMonitor(
            session_id=early.id,
            kind=MonitorKind.RUN,
            subject_id=watched.id,
            name="m",
            message="m",
        )
    )
    settled_ids: list[uuid.UUID] = []
    for _ in range(3):
        session = add_session(engine_db, user, project)
        monitor = AgentMonitor(
            session_id=session.id,
            kind=MonitorKind.RUN,
            subject_id=watched.id,
            name="m",
            message="m",
            state=MonitorState.FIRED,
            outcome={"status": "COMPLETED"},
            settled_at=_naive_now(engine_db),
        )
        engine_db.add(monitor)
        engine_db.flush()
        settled_ids.append(monitor.id)
    engine_db.commit()
    lost_ids = {run.id for run in lost}
    lost_leases = {run.concurrency_lease_id for run in lost}
    timed_out_ids = {run.id for run in timed_out}
    early_id = early.id

    instance_a, instance_b = _live(), _live()
    # Two rounds: the second delivers whatever the first only just settled.
    healths = asyncio.run(_two_rounds(rec, (instance_a, instance_b)))

    assert [h.total_failures for h in healths] == [0, 0]
    assert Counter(rec.dispatched) == dict.fromkeys(lost_ids, 1)
    assert Counter(rec.renewed) == dict.fromkeys(lost_leases, 1)
    assert Counter(cb.payload["run_id"] for cb in rec.callbacks) == {
        str(run_id): 1 for run_id in timed_out_ids
    }
    assert Counter(rec.cancelled) == dict.fromkeys(timed_out_ids, 1)
    assert Counter(rec.stopped) == dict.fromkeys(timed_out_ids, 1)
    engine_db.expire_all()
    for run_id in timed_out_ids:
        row = engine_db.get(Run, run_id)
        assert (row.status, row.status_reason) == (
            RunStatus.FAILED,
            REASON_TIMED_OUT,
        )
    siblings = engine_db.scalars(
        select(AgentMonitor).where(
            AgentMonitor.subject_id == watched.id,
            AgentMonitor.session_id == early_id,
        )
    ).all()
    assert sum(1 for m in siblings if m.state == MonitorState.FIRED) == 1
    delivered = Counter(i for d in rec.deliveries for i in d.monitor_ids)
    sibling_id = next(m.id for m in siblings if m.state == MonitorState.FIRED)
    assert delivered == dict.fromkeys([*settled_ids, sibling_id], 1)


def test_a_pass_that_outlives_its_lease_does_not_act_on_a_row_another_took(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Instance A claims a stale row, its lease lapses and B's pass takes the row.
    A's per-row fence then loses: no second renewal or dispatch, and A's final
    restamp leaves B's lease alone."""
    rec = _Recorder(monkeypatch)
    # B's dispatch must not freshen the row, or A would see nothing to adopt.
    monkeypatch.setattr(reconcile, "bump_heartbeat", lambda _run_id: None)
    project = add_project(engine_db, add_user(engine_db))
    run = _running(
        engine_db,
        project,
        age={"created_at": 3600, "heartbeat_at": 600},
        concurrency_lease_id=uuid.uuid4(),
    )
    run_id = run.id

    tokens_a = reconcile._claim_due_ids()
    assert set(tokens_a) == {run_id}
    with new_session() as db:
        db.execute(
            update(Run)
            .where(Run.id == run_id)
            .values(next_check_at=db_now(-STALE_AFTER))
        )
        db.commit()

    async def _passes() -> None:
        with as_instance(_live()):
            await reconcile.reconcile_runs()  # B claims and dispatches
        await reconcile._reconcile_claimed(tokens_a)  # A, past its lease

    asyncio.run(_passes())
    assert rec.dispatched == [run_id]
    assert len(rec.renewed) == 1

    with new_session() as db:
        before = db.get(Run, run_id).next_check_at
    reconcile._restamp(tokens_a)
    with new_session() as db:
        assert db.get(Run, run_id).next_check_at == before


async def _two_rounds(
    rec: _Recorder, instances: tuple[uuid.UUID, ...]
) -> list[tick.TickHealth]:
    await rec.tick(instances)
    return await rec.tick(instances)


def test_a_stopped_instances_rows_are_reaped_and_a_live_ones_stay(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = _Recorder(monkeypatch)
    user = add_user(engine_db)
    project = add_project(engine_db, user)
    instance_a, instance_b = _live(), _live()

    def _rows(owner: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
        session = add_session(engine_db, user, project)
        message = AgentMessage(
            session_id=session.id,
            role="assistant",
            parts={"version": 1, "parts": []},
            status=MessageStatus.STREAMING,
            heartbeat_at=db_now(),
        )
        claim_session = add_session(engine_db, user, project)
        run = _running(engine_db, project, age={"heartbeat_at": 1})
        monitor = AgentMonitor(
            session_id=claim_session.id,
            kind=MonitorKind.RUN,
            subject_id=run.id,
            name="m",
            message="m",
            delivered_at=db_now(),
            claimed_by_instance_id=owner,
        )
        engine_db.add_all([message, monitor])
        engine_db.commit()
        return message.id, monitor.id

    a_message, a_monitor = _rows(instance_a)
    b_message, b_monitor = _rows(instance_b)

    # Both live: a pass from either leaves everything alone.
    asyncio.run(rec.tick((instance_b,)))
    engine_db.expire_all()
    assert engine_db.get(AgentMessage, a_message).status == MessageStatus.STREAMING
    assert engine_db.get(AgentMonitor, a_monitor).delivered_at is not None

    # A stops heartbeating; B's next tick reaps A's rows only.
    with new_session() as db:
        row = db.get(Instance, instance_a)
        row.heartbeat_at = db_now(-STALE_AFTER - timedelta(seconds=30))
        # The turn's own heartbeat is what the reaper reads for it.
        db.get(AgentMessage, a_message).heartbeat_at = db_now(
            -TURN_STALE_AFTER - timedelta(seconds=30)
        )
        db.commit()
    asyncio.run(rec.tick((instance_b,)))

    engine_db.expire_all()
    a_msg = engine_db.get(AgentMessage, a_message)
    assert a_msg.status == MessageStatus.INTERRUPTED
    assert a_msg.completed_at is not None
    a_mon = engine_db.get(AgentMonitor, a_monitor)
    assert (a_mon.delivered_at, a_mon.claimed_by_instance_id) == (None, None)
    assert engine_db.get(AgentMessage, b_message).status == MessageStatus.STREAMING
    b_mon = engine_db.get(AgentMonitor, b_monitor)
    assert b_mon.delivered_at is not None
    assert b_mon.claimed_by_instance_id == instance_b
    assert engine_db.get(Instance, instance_a) is None
    assert engine_db.get(Instance, instance_b) is not None


def test_a_held_run_limits_lock_makes_the_sweep_a_no_op(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    if engine_db.get_bind().dialect.name != "postgresql":
        pytest.skip("advisory locks are Postgres-only")
    monkeypatch.setattr(settings_module.settings, "run_max_duration", 60)
    rec = _Recorder(monkeypatch)
    user = add_user(engine_db)
    project = add_project(engine_db, user)
    run = _running(
        engine_db,
        project,
        age={"started_at": 3600, "heartbeat_at": 1},
        callback_url=_HOOK,
    )
    run_id = run.id

    async def _sweeps() -> tuple[list[PendingCallback], list[PendingCallback]]:
        with new_session() as holder:
            assert try_advisory_xact_lock(holder, SweepLock.RUN_LIMITS)
            blocked = await reconcile.sweep_stuck_runs()
        return blocked, await reconcile.sweep_stuck_runs()

    blocked, released = asyncio.run(_sweeps())

    assert blocked == []
    assert [cb.payload["run_id"] for cb in released] == [str(run_id)]
    assert rec.cancelled == [run_id]
    engine_db.expire_all()
    assert engine_db.get(Run, run_id).status == RunStatus.FAILED
