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
from pypsa_app.backend.database import (
    SweepLock,
    db_now,
    new_session,
    try_advisory_xact_lock,
)
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Instance,
    Job,
    MessageStatus,
    Project,
)
from pypsa_app.backend.services.agent.status import TURN_BACKSTOP_SLACK
from pypsa_app.worker import reaper
from tests.support.agent_monitors import add_session
from tests.support.users import add_project, add_user
from tests.support.worker import IdleWorker

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

# Lease time left on an open job: negative means it lapsed that long ago.
_LAPSED = timedelta(seconds=-30)
_LIVE_LEASE = timedelta(seconds=25)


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
    db: Session, kind: str, ref_id: uuid.UUID, group_key: str, lease_left: timedelta
) -> None:
    """An open job whose lease has ``lease_left`` to run."""
    job = jobs.enqueue(db, kind, ref_id, group_key=group_key)  # type: ignore[arg-type]
    job.lease_until = db_now(lease_left)


def _job_done(db: Session, kind: str, ref_id: uuid.UUID) -> bool:
    db.expire_all()
    return (
        db.scalars(select(Job).where(Job.kind == kind, Job.ref_id == ref_id))
        .one()
        .done_at
        is not None
    )


class _Rows:
    """One streaming turn."""

    def __init__(
        self,
        db: Session,
        tmp_path: Path,
        owner: uuid.UUID | None,
        turn_lease: timedelta = _LIVE_LEASE,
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
        _open_job(db, "turn", self.message.id, f"session:{session.id}", turn_lease)
        db.commit()
        self.message_id = self.message.id
        db.refresh(project)
        db.expunge(project)

    def state(self, db: Session) -> str:
        db.expire_all()
        return db.get(AgentMessage, self.message_id).status


def test_reaps_a_stale_instances_rows(engine_db: Session, tmp_path: Path) -> None:
    rows = _Rows(engine_db, tmp_path, _stale(), turn_lease=_LAPSED)

    result = reaper.reap()

    assert result.turns == 1
    assert rows.state(engine_db) == "interrupted"
    assert _job_done(engine_db, "turn", rows.message_id)
    assert engine_db.get(AgentMessage, rows.message_id).completed_at is not None


def test_leaves_a_live_instances_rows(engine_db: Session, tmp_path: Path) -> None:
    owner = _live()
    rows = _Rows(engine_db, tmp_path, owner)

    result = reaper.reap()

    assert result.turns == 0
    assert rows.state(engine_db) == "streaming"


def test_reaps_rows_whose_owner_has_no_instance_row(
    engine_db: Session, tmp_path: Path
) -> None:
    rows = _Rows(engine_db, tmp_path, uuid.uuid4(), turn_lease=_LAPSED)

    result = reaper.reap()

    assert result.turns == 1
    assert rows.state(engine_db) == "interrupted"


def _turn(db: Session, tmp_path: Path, *, lease_left: timedelta) -> uuid.UUID:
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
    _open_job(db, "turn", message.id, f"session:{session.id}", lease_left)
    db.commit()
    return message.id


def test_a_turn_whose_lease_lapsed_is_interrupted_with_its_parts_kept(
    engine_db: Session, tmp_path: Path
) -> None:
    stale = _turn(engine_db, tmp_path, lease_left=_LAPSED)
    fresh = _turn(engine_db, tmp_path, lease_left=_LIVE_LEASE)

    assert reaper.reap().turns == 1

    engine_db.expire_all()
    row = engine_db.get(AgentMessage, stale)
    assert row.status == MessageStatus.INTERRUPTED
    assert row.completed_at is not None
    assert row.parts["parts"][0]["text"] == "kept"
    assert _job_done(engine_db, "turn", stale)
    assert engine_db.get(AgentMessage, fresh).status == MessageStatus.STREAMING
    assert not _job_done(engine_db, "turn", fresh)


def test_a_turn_past_the_backstop_is_interrupted_despite_a_live_lease(
    engine_db: Session, tmp_path: Path
) -> None:
    turn = _turn(engine_db, tmp_path, lease_left=_LIVE_LEASE)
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


class TestBootInLocalMode:
    """create_app boots in local mode; server mode needs valkey for its rate limits."""

    @pytest.fixture
    def settings_overrides(self) -> dict[str, object]:
        return {"mode": "local"}

    def test_failing_deregister_does_not_mask_the_boot_error(
        self, engine_db: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pypsa_app.backend import boot

        def _boom(*_a: object, **_k: object) -> None:
            raise RuntimeError("late boot step failed")

        def _deregister_boom() -> None:
            raise OSError("deregister down")

        monkeypatch.setattr(boot, "verify_exec_host_runtime", _boom)
        monkeypatch.setattr(liveness, "deregister", _deregister_boom)

        with pytest.raises(RuntimeError, match="late boot step failed"):
            with TestClient(create_app(worker_factory=IdleWorker)):
                pass

    def test_boot_leaves_stale_rows_for_the_reaper(
        self, engine_db: Session, tmp_path: Path
    ) -> None:
        """The lifespan no longer heals: a booted app leaves them until a pass."""
        owner = uuid.uuid4()
        with new_session() as db:
            rows = _Rows(db, tmp_path, owner, turn_lease=_LAPSED)

        with TestClient(create_app(worker_factory=IdleWorker)):
            pass

        with new_session() as db:
            assert rows.state(db) == "streaming"

        reaper.reap()

        with new_session() as db:
            assert rows.state(db) == "interrupted"

    def test_failed_boot_deregisters_its_instance(
        self, engine_db: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pypsa_app.backend import boot

        def _boom(*_a: object, **_k: object) -> None:
            raise RuntimeError("late boot step failed")

        monkeypatch.setattr(boot, "verify_exec_host_runtime", _boom)
        with new_session() as db:
            before = set(db.scalars(select(Instance.id)))

        with pytest.raises(RuntimeError, match="late boot step failed"):
            with TestClient(create_app(worker_factory=IdleWorker)):
                pass

        with new_session() as db:
            assert set(db.scalars(select(Instance.id))) == before


def test_concurrent_reap_returns_zeros_while_the_lock_is_held(
    engine_db: Session, tmp_path: Path
) -> None:
    if engine_db.get_bind().dialect.name != "postgresql":
        pytest.skip("advisory locks need postgres")
    _Rows(engine_db, tmp_path, _stale(), turn_lease=_LAPSED, run_lease=_LAPSED)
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


def test_the_result_has_no_claims_field() -> None:
    assert not hasattr(reaper.ReapResult(), "claims")
    assert reaper.ReapResult(1, 2, 3).total == 6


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
