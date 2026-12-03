"""Two api instances tick one database: no duplicate side effects.

Two simulated instances (``as_instance``) run full tick passes concurrently over
one DB, sqlite and postgres alike. Job control, the callback sender and the
the delivery jobs are real rows, so each test counts the side effects the passes
would have fired.
"""

from __future__ import annotations

import asyncio
import uuid
from collections import Counter
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select

from pypsa_app.backend import jobs
from pypsa_app.backend.database import (
    SweepLock,
    db_now,
    new_session,
    try_advisory_xact_lock,
)
from pypsa_app.backend.liveness import STALE_AFTER, as_instance
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    Instance,
    Job,
    LedgerEntry,
    MessageStatus,
    MonitorKind,
    MonitorState,
    Run,
    RunJob,
    RunJobStatus,
    RunStatus,
)
from pypsa_app.backend.services.agent.session_log import MemorySessionLog
from pypsa_app.backend.services.metering import update_wallet
from pypsa_app.backend.services.runs import reconcile
from pypsa_app.backend.services.runs.status import REASON_TIMED_OUT
from pypsa_app.worker import tick
from tests.support.agent import evaluate_monitors
from tests.support.agent_monitors import add_run, add_session, arm_run
from tests.support.callbacks import record_callbacks
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.runs.callback import PendingCallback

_HOOK = "http://listener.invalid/hook"


class _Recorder:
    """Every side effect the passes would have fired."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sender = record_callbacks()
        self.stopped: list[uuid.UUID] = []
        self.tasks: list[asyncio.Task[Any]] = []

        async def _stop(run_id: uuid.UUID) -> None:
            self.stopped.append(run_id)

        monkeypatch.setattr(reconcile, "stop_job", _stop)

    @property
    def callbacks(self) -> list[PendingCallback]:
        return self.sender.awaited

    async def tick(self, instances: tuple[uuid.UUID, ...]) -> list[tick.TickHealth]:
        """One full tick pass per instance, all started together."""
        healths = [tick.TickHealth() for _ in instances]

        async def _pass(instance_id: uuid.UUID, health: tick.TickHealth) -> None:
            with as_instance(instance_id):
                await tick.tick_once(health, self.tasks.append, log=MemorySessionLog())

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


def test_the_sweep_fires_each_callback_once_and_each_session_gets_one_delivery(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_override(mode="server", run_max_duration=60)
    rec = _Recorder(monkeypatch)
    user = add_user(engine_db)
    project = add_project(engine_db, user)

    timed_out = [
        _running(
            engine_db,
            project,
            age={"created_at": 3600, "started_at": 3600},
            callback_url=_HOOK,
        )
        for _ in range(2)
    ]
    watched = _running(engine_db, project, age={"started_at": 1})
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
    timed_out_ids = {run.id for run in timed_out}
    early_id = early.id

    instance_a, instance_b = _live(), _live()
    # Two rounds, the second sees whatever the first only just settled.
    healths = asyncio.run(_two_rounds(rec, (instance_a, instance_b)))

    assert [h.total_failures for h in healths] == [0, 0]
    assert Counter(cb.payload["run_id"] for cb in rec.callbacks) == {
        str(run_id): 1 for run_id in timed_out_ids
    }
    assert Counter(rec.stopped) == dict.fromkeys(timed_out_ids, 1)
    engine_db.expire_all()
    for run_id in timed_out_ids:
        row = engine_db.get(Run, run_id)
        assert (row.status, row.status_reason) == (
            RunStatus.FAILED,
            REASON_TIMED_OUT,
        )
    early_monitor = engine_db.scalars(
        select(AgentMonitor).where(AgentMonitor.session_id == early_id)
    ).one()
    assert early_monitor.state == MonitorState.ARMED
    assert early_monitor.early_fired_at is not None
    delivery_jobs = engine_db.scalars(select(Job).where(Job.kind == "delivery")).all()
    watching = {
        engine_db.get(AgentMonitor, monitor_id).session_id for monitor_id in settled_ids
    }
    assert Counter(job.ref_id for job in delivery_jobs) == dict.fromkeys(
        [*watching, early_id], 1
    )


async def _two_rounds(
    rec: _Recorder, instances: tuple[uuid.UUID, ...]
) -> list[tick.TickHealth]:
    await rec.tick(instances)
    return await rec.tick(instances)


def test_a_stopped_instances_turn_is_reaped_and_a_live_ones_stays(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = _Recorder(monkeypatch)
    user = add_user(engine_db)
    project = add_project(engine_db, user)
    instance_a, instance_b = _live(), _live()

    def _turn(owner: uuid.UUID) -> uuid.UUID:
        session = add_session(engine_db, user, project)
        message = AgentMessage(
            session_id=session.id,
            role="assistant",
            parts={"version": 1, "parts": []},
            status=MessageStatus.STREAMING,
        )
        engine_db.add(message)
        engine_db.flush()
        job = jobs.enqueue(
            engine_db, "turn", message.id, group_key=f"session:{session.id}"
        )
        job.claimed_by = owner
        job.lease_until = db_now(jobs.LEASE["turn"])
        engine_db.commit()
        return message.id

    a_message = _turn(instance_a)
    b_message = _turn(instance_b)

    # Both live: a pass from either leaves everything alone.
    asyncio.run(rec.tick((instance_b,)))
    engine_db.expire_all()
    assert engine_db.get(AgentMessage, a_message).status == MessageStatus.STREAMING

    # A stops heartbeating and its lease lapses; B's next tick reaps A's rows only.
    with new_session() as db:
        row = db.get(Instance, instance_a)
        row.heartbeat_at = db_now(-STALE_AFTER - timedelta(seconds=30))
        # The turn's own lease is what the reaper reads for it.
        db.scalars(
            select(Job).where(Job.ref_id == a_message)
        ).one().lease_until = db_now(-timedelta(seconds=30))
        db.commit()
    asyncio.run(rec.tick((instance_b,)))

    engine_db.expire_all()
    a_msg = engine_db.get(AgentMessage, a_message)
    assert a_msg.status == MessageStatus.INTERRUPTED
    assert a_msg.completed_at is not None
    assert engine_db.get(AgentMessage, b_message).status == MessageStatus.STREAMING
    assert engine_db.get(Instance, instance_a) is None
    assert engine_db.get(Instance, instance_b) is not None


def test_a_held_reconcile_lock_makes_the_sweep_a_no_op(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    if engine_db.get_bind().dialect.name != "postgresql":
        pytest.skip("advisory locks are Postgres-only")
    settings_override(mode="server", run_max_duration=60)
    rec = _Recorder(monkeypatch)
    user = add_user(engine_db)
    project = add_project(engine_db, user)
    run = _running(
        engine_db,
        project,
        age={"started_at": 3600},
        callback_url=_HOOK,
    )
    run_id = run.id

    async def _sweeps() -> tuple[list[PendingCallback], list[PendingCallback]]:
        with new_session() as holder:
            assert try_advisory_xact_lock(holder, SweepLock.RECONCILE)
            blocked = await reconcile.sweep_stuck_runs()
        return blocked, await reconcile.sweep_stuck_runs()

    blocked, released = asyncio.run(_sweeps())

    assert blocked == []
    assert [cb.payload["run_id"] for cb in released] == [str(run_id)]
    assert rec.stopped == [run_id]
    engine_db.expire_all()
    assert engine_db.get(Run, run_id).status == RunStatus.FAILED


def test_a_held_monitors_lock_makes_the_evaluate_pass_a_no_op(
    engine_db: Session,
) -> None:
    if engine_db.get_bind().dialect.name != "postgresql":
        pytest.skip("advisory locks are Postgres-only")
    user = add_user(engine_db)
    project = add_project(engine_db, user)
    session = add_session(engine_db, user, project)
    run = add_run(engine_db, project=project, status=RunStatus.COMPLETED)
    monitor = arm_run(engine_db, session, run)
    monitor_id, session_id = monitor.id, session.id

    async def _passes() -> None:
        with new_session() as holder:
            assert try_advisory_xact_lock(holder, SweepLock.MONITORS)
            await evaluate_monitors(MemorySessionLog())
            engine_db.expire_all()
            assert engine_db.get(AgentMonitor, monitor_id).state == MonitorState.ARMED
            assert jobs.open_job(engine_db, "delivery", session_id) is None
        await evaluate_monitors(MemorySessionLog())

    asyncio.run(_passes())

    engine_db.expire_all()
    assert engine_db.get(AgentMonitor, monitor_id).state == MonitorState.FIRED
    assert jobs.open_job(engine_db, "delivery", session_id) is not None


def test_two_replicas_topping_up_write_one_row_per_wallet(engine_db: Session) -> None:
    settings_override(mode="server", billing_enabled=True)
    user = add_user(engine_db)
    update_wallet(engine_db, user.id, {"monthly_credit": 5_000_000})

    async def _both() -> None:
        await asyncio.gather(
            asyncio.to_thread(tick.top_up_wallets),
            asyncio.to_thread(tick.top_up_wallets),
        )

    asyncio.run(_both())

    engine_db.expire_all()
    rows = engine_db.scalars(select(LedgerEntry)).all()
    assert [r.amount for r in rows] == [5_000_000]
