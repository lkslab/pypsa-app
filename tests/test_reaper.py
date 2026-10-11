"""The reaper: rows of stopped instances and silent turns settle, live ones stay."""

from __future__ import annotations

import threading
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select, update

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import liveness
from pypsa_app.backend.claims import SweepLock, db_now, try_advisory_xact_lock
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import read_report_outputs, write_report_outputs
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    Instance,
    MessageStatus,
    MonitorKind,
    Project,
    Report,
)
from pypsa_app.backend.services.agent.status import (
    TURN_BACKSTOP_SLACK,
    TURN_STALE_AFTER,
)
from pypsa_app.backend.tasks import reaper
from tests.helpers.agent_monitors import add_run, add_session
from tests.helpers.users import add_project, add_user

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import ORMExecuteState, Session

_STALE_TURN = TURN_STALE_AFTER + timedelta(seconds=30)

_RUNNING = {
    "run": {
        "state": "running",
        "started": "2024-01-01T00:00:00",
        "finished": None,
        "total": 1,
        "index": 0,
        "reason": None,
    },
    "cells": [],
}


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


class _Rows:
    """One streaming turn, one half-claimed monitor and one running report."""

    def __init__(
        self,
        db: Session,
        tmp_path: Path,
        owner: uuid.UUID | None,
        turn_age: timedelta = timedelta(seconds=1),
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
            heartbeat_at=db_now(-turn_age),
        )
        db.add(self.message)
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
        self.report = Report(
            project_id=project.id, name="R", run_owner_instance_id=owner
        )
        db.add(self.report)
        db.commit()
        self.message_id = self.message.id
        self.monitor_id = self.monitor.id
        self.report_id = self.report.id
        db.refresh(project)
        db.expunge(project)
        write_report_outputs(project, self.report_id, _RUNNING)

    def state(self, db: Session) -> tuple[str, bool, uuid.UUID | None, str | None]:
        db.expire_all()
        data = read_report_outputs(self.project, self.report_id)
        assert data is not None
        return (
            db.get(AgentMessage, self.message_id).status,
            db.get(AgentMonitor, self.monitor_id).delivered_at is not None,
            db.get(Report, self.report_id).run_owner_instance_id,
            data["run"]["state"],
        )


def test_reaps_a_stale_instances_rows(engine_db: Session, tmp_path: Path) -> None:
    rows = _Rows(engine_db, tmp_path, _stale(), turn_age=_STALE_TURN)

    result = reaper.reap()

    assert (result.turns, result.claims, result.report_runs) == (1, 1, 1)
    status, claimed, owner, sidecar = rows.state(engine_db)
    assert (status, claimed, owner, sidecar) == ("interrupted", False, None, "error")
    data = read_report_outputs(rows.project, rows.report_id)
    assert data["run"]["reason"] == "The app instance running this report went away"
    assert data["run"]["finished"] is not None
    assert engine_db.get(AgentMessage, rows.message_id).completed_at is not None
    assert engine_db.get(AgentMonitor, rows.monitor_id).claimed_by_instance_id is None


def test_leaves_a_live_instances_rows(engine_db: Session, tmp_path: Path) -> None:
    owner = _live()
    rows = _Rows(engine_db, tmp_path, owner)

    result = reaper.reap()

    assert (result.turns, result.claims, result.report_runs) == (0, 0, 0)
    assert rows.state(engine_db) == ("streaming", True, owner, "running")


def test_reaps_rows_whose_owner_has_no_instance_row(
    engine_db: Session, tmp_path: Path
) -> None:
    rows = _Rows(engine_db, tmp_path, uuid.uuid4(), turn_age=_STALE_TURN)

    result = reaper.reap()

    assert (result.turns, result.claims, result.report_runs) == (1, 1, 1)
    assert rows.state(engine_db) == ("interrupted", False, None, "error")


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
        heartbeat_at=db_now(-heartbeat_age),
    )
    db.add(message)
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
    assert engine_db.get(AgentMessage, fresh).status == MessageStatus.STREAMING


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


def test_unwritable_sidecar_keeps_the_owner_for_the_next_pass(
    engine_db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.services.reports import cell_runs

    stale = _stale()
    rows = _Rows(engine_db, tmp_path, stale)

    def _boom(*_a: object, **_k: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr(cell_runs, "write_report_outputs", _boom)
    assert reaper.reap().report_runs == 0
    assert rows.state(engine_db)[2] == stale

    monkeypatch.undo()
    assert reaper.reap().report_runs == 1


def test_a_clean_report_owner_is_cleared_without_a_sidecar_rewrite(
    engine_db: Session, tmp_path: Path
) -> None:
    rows = _Rows(engine_db, tmp_path, _stale())
    write_report_outputs(
        rows.project,
        rows.report_id,
        {"run": {**_RUNNING["run"], "state": "done"}, "cells": []},
    )

    reaper.reap()

    assert rows.state(engine_db)[2:] == (None, "done")


def test_owner_restamped_before_the_locked_recheck_is_left_alone(
    engine_db: Session, tmp_path: Path
) -> None:
    from pypsa_app.backend.services.reports.cell_runs import reap_stale_report_runs

    rows = _Rows(engine_db, tmp_path, _stale())
    live = _live()
    fired: list[bool] = []

    def _restamp(state: ORMExecuteState) -> None:
        # Only the locked re-check carries FOR UPDATE, so the re-stamp lands
        # after the candidate select and before the guarded one.
        if fired or state.statement._for_update_arg is None:  # type: ignore[union-attr]
            return
        fired.append(True)
        with new_session() as other:
            other.execute(
                update(Report)
                .where(Report.id == rows.report_id)
                .values(run_owner_instance_id=live)
            )
            other.commit()

    event.listen(engine_db, "do_orm_execute", _restamp)
    try:
        assert reap_stale_report_runs(engine_db) == 0
    finally:
        event.remove(engine_db, "do_orm_execute", _restamp)
    engine_db.rollback()

    assert fired
    assert rows.state(engine_db)[2:] == (live, "running")


def test_failing_deregister_does_not_mask_the_boot_error(
    app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_factory()
    from pypsa_app.backend import main

    def _boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("late boot step failed")

    def _deregister_boom() -> None:
        raise OSError("deregister down")

    monkeypatch.setattr(main, "verify_agent_runtime", _boom)
    monkeypatch.setattr(liveness, "deregister", _deregister_boom)

    with pytest.raises(RuntimeError, match="late boot step failed"):
        with TestClient(create_app(settings_module.settings)):
            pass


def test_concurrent_reap_returns_zeros_while_the_lock_is_held(
    engine_db: Session, tmp_path: Path
) -> None:
    if engine_db.get_bind().dialect.name != "postgresql":
        pytest.skip("advisory locks need postgres")
    _Rows(engine_db, tmp_path, _stale(), turn_age=_STALE_TURN)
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
        rows = _Rows(db, tmp_path, owner, turn_age=_STALE_TURN)

    with TestClient(create_app(settings_module.settings)):
        pass

    with new_session() as db:
        assert rows.state(db) == ("streaming", True, owner, "running")

    reaper.reap()

    with new_session() as db:
        assert rows.state(db) == ("interrupted", False, None, "error")


def test_failed_boot_deregisters_its_instance(
    app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_factory()
    from pypsa_app.backend import main

    def _boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("late boot step failed")

    monkeypatch.setattr(main, "verify_agent_runtime", _boom)
    with new_session() as db:
        before = set(db.scalars(select(Instance.id)))

    with pytest.raises(RuntimeError, match="late boot step failed"):
        with TestClient(create_app(settings_module.settings)):
            pass

    with new_session() as db:
        assert set(db.scalars(select(Instance.id))) == before
