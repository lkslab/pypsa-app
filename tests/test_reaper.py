"""The reaper: rows of stopped instances and silent turns settle, live ones stay."""

from __future__ import annotations

import threading
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import jobs, liveness
from pypsa_app.backend.claims import SweepLock, db_now, try_advisory_xact_lock
from pypsa_app.backend.database import new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    Instance,
    Job,
    MessageStatus,
    MonitorKind,
    Project,
    Report,
    ReportCellRun,
    ReportRunStatus,
)
from pypsa_app.backend.services.agent.status import (
    TURN_BACKSTOP_SLACK,
    TURN_STALE_AFTER,
)
from pypsa_app.backend.services.reports.cell_runs import (
    REPORT_RUN_BACKSTOP_SLACK,
    REPORT_RUN_STALE_AFTER,
)
from pypsa_app.backend.tasks import reaper
from tests.helpers.agent_monitors import add_run, add_session
from tests.helpers.users import add_project, add_user

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

_STALE_TURN = TURN_STALE_AFTER + timedelta(seconds=30)

_STALE_RUN = REPORT_RUN_STALE_AFTER + timedelta(seconds=30)


def _instance(heartbeat_age: timedelta, instance_id: uuid.UUID | None = None):
    instance_id = instance_id or uuid.uuid4()
    with new_session() as s:
        now = s.execute(select(db_now())).scalar_one()
        s.add(
            Instance(
                id=instance_id,
                started_at=now,
                heartbeat_at=db_now(-heartbeat_age),
                hostname="h",
                pid=1,
            )
        )
        s.commit()
    return instance_id


def _stale() -> uuid.UUID:
    return _instance(liveness.STALE_AFTER + timedelta(seconds=30))


def _live() -> uuid.UUID:
    return _instance(timedelta(seconds=1))


def _open_job(
    db: Session, kind: str, ref_id: uuid.UUID, group_key: str, heartbeat_age: timedelta
) -> None:
    """An open job whose last heartbeat is ``heartbeat_age`` old."""
    job = jobs.enqueue(db, kind, ref_id, group_key=group_key)  # type: ignore[arg-type]
    job.heartbeat_at = db_now(-heartbeat_age)


def _job_done(db: Session, kind: str, ref_id: uuid.UUID) -> bool:
    db.expire_all()
    return (
        db.scalars(select(Job).where(Job.kind == kind, Job.ref_id == ref_id))
        .one()
        .done_at
        is not None
    )


class _Rows:
    """One streaming turn, one half-claimed monitor and one running report run."""

    def __init__(
        self,
        db: Session,
        tmp_path: Path,
        owner: uuid.UUID | None,
        turn_age: timedelta = timedelta(seconds=1),
        run_age: timedelta = timedelta(seconds=1),
    ) -> None:
        user = add_user(db)
        project = add_project(db, user)
        project.path = str(tmp_path / uuid.uuid4().hex)
        db.commit()
        self.project: Project = project
        session: AgentSession = add_session(db, user, project)
        self.message = AgentMessage(
            session_id=session.id,
            role="assistant",
            parts={"version": 1, "parts": []},
            status=MessageStatus.STREAMING,
        )
        db.add(self.message)
        db.flush()
        _open_job(db, "turn", self.message.id, f"session:{session.id}", turn_age)
        run = add_run(db, project=project)
        self.monitor = AgentMonitor(
            session_id=session.id,
            kind=MonitorKind.RUN,
            subject_id=run.id,
            name="m",
            message="m",
            delivered_at=db_now(),
            claimed_by_instance_id=owner,
        )
        db.add(self.monitor)
        self.report = Report(project_id=project.id, name="R")
        db.add(self.report)
        db.flush()
        self.run = ReportCellRun(
            report_id=self.report.id,
            status=ReportRunStatus.RUNNING,
            total=1,
        )
        db.add(self.run)
        db.flush()
        _open_job(db, "cell_run", self.run.id, f"report:{self.report.id}", run_age)
        db.commit()
        self.run_id = self.run.id
        self.message_id = self.message.id
        self.monitor_id = self.monitor.id
        self.report_id = self.report.id
        db.refresh(project)
        db.expunge(project)

    def state(self, db: Session) -> tuple[str, bool, str]:
        db.expire_all()
        return (
            db.get(AgentMessage, self.message_id).status,
            db.get(AgentMonitor, self.monitor_id).delivered_at is not None,
            db.get(ReportCellRun, self.run_id).status,
        )


def test_reaps_a_stale_instances_rows(engine_db: Session, tmp_path: Path) -> None:
    rows = _Rows(
        engine_db, tmp_path, _stale(), turn_age=_STALE_TURN, run_age=_STALE_RUN
    )

    result = reaper.reap()

    assert (result.turns, result.claims, result.report_runs) == (1, 1, 1)
    assert rows.state(engine_db) == ("interrupted", False, "error")
    run = engine_db.get(ReportCellRun, rows.run_id)
    assert run.reason == "The execution host stopped reporting this run"
    assert run.finished_at is not None
    assert _job_done(engine_db, "cell_run", rows.run_id)
    assert _job_done(engine_db, "turn", rows.message_id)
    assert engine_db.get(AgentMessage, rows.message_id).completed_at is not None
    assert engine_db.get(AgentMonitor, rows.monitor_id).claimed_by_instance_id is None


def test_leaves_a_live_instances_rows(engine_db: Session, tmp_path: Path) -> None:
    owner = _live()
    rows = _Rows(engine_db, tmp_path, owner)

    result = reaper.reap()

    assert (result.turns, result.claims, result.report_runs) == (0, 0, 0)
    assert rows.state(engine_db) == ("streaming", True, "running")


def test_reaps_rows_whose_owner_has_no_instance_row(
    engine_db: Session, tmp_path: Path
) -> None:
    rows = _Rows(
        engine_db, tmp_path, uuid.uuid4(), turn_age=_STALE_TURN, run_age=_STALE_RUN
    )

    result = reaper.reap()

    assert (result.turns, result.claims, result.report_runs) == (1, 1, 1)
    assert rows.state(engine_db) == ("interrupted", False, "error")


def _turn(db: Session, tmp_path: Path, *, heartbeat_age: timedelta) -> uuid.UUID:
    user = add_user(db)
    project = add_project(db, user)
    project.path = str(tmp_path / uuid.uuid4().hex)
    session = add_session(db, user, project)
    message = AgentMessage(
        session_id=session.id,
        role="assistant",
        parts={"version": 1, "parts": [{"type": "text", "text": "kept"}]},
        status=MessageStatus.STREAMING,
    )
    db.add(message)
    db.flush()
    _open_job(db, "turn", message.id, f"session:{session.id}", heartbeat_age)
    db.commit()
    return message.id


def test_a_stale_turn_heartbeat_is_interrupted_with_its_parts_kept(
    engine_db: Session, tmp_path: Path
) -> None:
    stale = _turn(engine_db, tmp_path, heartbeat_age=_STALE_TURN)
    fresh = _turn(engine_db, tmp_path, heartbeat_age=timedelta(seconds=5))

    assert reaper.reap().turns == 1

    engine_db.expire_all()
    row = engine_db.get(AgentMessage, stale)
    assert row.status == MessageStatus.INTERRUPTED
    assert row.completed_at is not None
    assert row.parts["parts"][0]["text"] == "kept"
    assert _job_done(engine_db, "turn", stale)
    assert engine_db.get(AgentMessage, fresh).status == MessageStatus.STREAMING
    assert not _job_done(engine_db, "turn", fresh)


def test_a_turn_past_the_backstop_is_interrupted_despite_a_fresh_heartbeat(
    engine_db: Session, tmp_path: Path
) -> None:
    turn = _turn(engine_db, tmp_path, heartbeat_age=timedelta(seconds=1))
    old = db_now(
        -(
            timedelta(seconds=settings_module.settings.agent_turn_timeout)
            + TURN_BACKSTOP_SLACK
        )
        - timedelta(seconds=10)
    )
    engine_db.execute(
        update(AgentMessage).where(AgentMessage.id == turn).values(created_at=old)
    )
    engine_db.commit()

    assert reaper.reap().turns == 1

    engine_db.expire_all()
    assert engine_db.get(AgentMessage, turn).status == MessageStatus.INTERRUPTED
    assert _job_done(engine_db, "turn", turn)


def test_a_queued_turn_no_worker_claimed_is_interrupted_past_the_backstop(
    engine_db: Session, tmp_path: Path
) -> None:
    user = add_user(engine_db)
    project = add_project(engine_db, user)
    project.path = str(tmp_path / uuid.uuid4().hex)
    session = add_session(engine_db, user, project)
    message = AgentMessage(
        session_id=session.id,
        role="assistant",
        parts={},
        status=MessageStatus.QUEUED,
        created_at=db_now(
            -(
                timedelta(seconds=settings_module.settings.agent_turn_timeout)
                + TURN_BACKSTOP_SLACK
                + timedelta(seconds=10)
            )
        ),
    )
    engine_db.add(message)
    engine_db.flush()
    jobs.enqueue(engine_db, "turn", message.id, group_key=f"session:{session.id}")
    engine_db.commit()

    assert reaper.reap().turns == 1

    engine_db.expire_all()
    assert engine_db.get(AgentMessage, message.id).status == MessageStatus.INTERRUPTED
    assert _job_done(engine_db, "turn", message.id)


def test_a_queued_turn_inside_the_backstop_is_left_for_its_worker(
    engine_db: Session, tmp_path: Path
) -> None:
    user = add_user(engine_db)
    project = add_project(engine_db, user)
    project.path = str(tmp_path / uuid.uuid4().hex)
    session = add_session(engine_db, user, project)
    message = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status=MessageStatus.QUEUED
    )
    engine_db.add(message)
    engine_db.flush()
    jobs.enqueue(engine_db, "turn", message.id, group_key=f"session:{session.id}")
    engine_db.commit()

    assert reaper.reap().turns == 0

    engine_db.expire_all()
    assert engine_db.get(AgentMessage, message.id).status == MessageStatus.QUEUED
    assert not _job_done(engine_db, "turn", message.id)


def test_deletes_stale_instances_and_keeps_live_and_self(engine_db: Session) -> None:
    stale, live = _stale(), _live()
    me = liveness.register()

    result = reaper.reap()

    assert result.instances == 1
    engine_db.expire_all()
    assert engine_db.get(Instance, stale) is None
    assert engine_db.get(Instance, live) is not None
    assert engine_db.get(Instance, me) is not None


def test_stale_self_row_is_kept(engine_db: Session) -> None:
    """A tick running past the stale window must not delete its own row."""
    me = liveness.register()
    with new_session() as s:
        s.execute(
            update(Instance)
            .where(Instance.id == me)
            .values(heartbeat_at=db_now(-liveness.STALE_AFTER - timedelta(seconds=5)))
        )
        s.commit()

    reaper.reap()

    engine_db.expire_all()
    assert engine_db.get(Instance, me) is not None


def test_a_run_past_the_backstop_times_out_despite_a_fresh_heartbeat(
    engine_db: Session, tmp_path: Path
) -> None:
    rows = _Rows(engine_db, tmp_path, _live())
    backstop = (
        timedelta(seconds=settings_module.settings.report_run_job_timeout)
        + REPORT_RUN_BACKSTOP_SLACK
    )
    with new_session() as s:
        s.execute(
            update(ReportCellRun)
            .where(ReportCellRun.id == rows.run_id)
            .values(created_at=db_now(-backstop - timedelta(seconds=5)))
        )
        s.commit()

    assert reaper.reap().report_runs == 1

    engine_db.expire_all()
    run = engine_db.get(ReportCellRun, rows.run_id)
    assert (run.status, run.reason) == (
        ReportRunStatus.TIMEOUT,
        "The run exceeded its time limit",
    )
    assert _job_done(engine_db, "cell_run", rows.run_id)


def test_a_settled_run_is_left_alone_and_reaping_touches_no_file(
    engine_db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.services.reports import cell_runs

    rows = _Rows(engine_db, tmp_path, _live(), run_age=_STALE_RUN)
    with new_session() as s:
        s.execute(
            update(ReportCellRun)
            .where(ReportCellRun.id == rows.run_id)
            .values(status=ReportRunStatus.DONE)
        )
        s.commit()

    def _boom(*_a: object, **_k: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr(cell_runs, "write_report_outputs", _boom)

    assert reaper.reap().report_runs == 0
    assert rows.state(engine_db)[2] == "done"


def test_failing_deregister_does_not_mask_the_boot_error(
    app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_factory()
    from pypsa_app.backend import boot

    def _boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("late boot step failed")

    def _deregister_boom() -> None:
        raise OSError("deregister down")

    monkeypatch.setattr(boot, "verify_exec_host_runtime", _boom)
    monkeypatch.setattr(liveness, "deregister", _deregister_boom)

    with pytest.raises(RuntimeError, match="late boot step failed"):
        with TestClient(create_app()):
            pass


def test_concurrent_reap_returns_zeros_while_the_lock_is_held(
    engine_db: Session, tmp_path: Path
) -> None:
    if engine_db.get_bind().dialect.name != "postgresql":
        pytest.skip("advisory locks need postgres")
    _Rows(engine_db, tmp_path, _stale(), turn_age=_STALE_TURN, run_age=_STALE_RUN)
    holding = threading.Event()
    release = threading.Event()

    def _hold() -> None:
        with new_session() as s:
            assert try_advisory_xact_lock(s, SweepLock.REAPER)
            holding.set()
            release.wait(10)

    holder = threading.Thread(target=_hold)
    holder.start()
    try:
        assert holding.wait(10)
        assert reaper.reap().total == 0
    finally:
        release.set()
        holder.join()

    assert reaper.reap().turns == 1


def test_boot_leaves_stale_rows_for_the_reaper(app_factory, tmp_path: Path) -> None:
    """The lifespan no longer heals: a booted app leaves them until a pass."""
    app_factory()
    owner = uuid.uuid4()
    with new_session() as db:
        rows = _Rows(db, tmp_path, owner, turn_age=_STALE_TURN, run_age=_STALE_RUN)

    with TestClient(create_app()):
        pass

    with new_session() as db:
        assert rows.state(db) == ("streaming", True, "running")

    reaper.reap()

    with new_session() as db:
        assert rows.state(db) == ("interrupted", False, "error")


def test_failed_boot_deregisters_its_instance(
    app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_factory()
    from pypsa_app.backend import boot

    def _boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("late boot step failed")

    monkeypatch.setattr(boot, "verify_exec_host_runtime", _boom)
    with new_session() as db:
        before = set(db.scalars(select(Instance.id)))

    with pytest.raises(RuntimeError, match="late boot step failed"):
        with TestClient(create_app()):
            pass

    with new_session() as db:
        assert set(db.scalars(select(Instance.id))) == before


def test_the_pass_prunes_jobs_and_tasks_past_retention(engine_db: Session) -> None:
    old = db_now(-jobs.JOB_RETENTION - timedelta(hours=1))
    done_old, done_new, open_job = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    engine_db.add_all(
        [
            Job(kind="run", ref_id=done_old, done_at=old),
            Job(kind="run", ref_id=done_new, done_at=db_now()),
            Job(kind="run", ref_id=open_job),
        ]
    )
    engine_db.commit()

    assert reaper.reap().pruned == 1

    engine_db.expire_all()
    left = set(engine_db.scalars(select(Job.ref_id)))
    assert left == {done_new, open_job}
    assert reaper.reap().pruned == 0
