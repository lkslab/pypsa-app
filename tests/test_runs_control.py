"""Tests for `services.runs.control`, where cancel flags a held run or settles an unheld
one.

`stop_job` is the best-effort follow-up.
"""

import logging
import uuid

import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.jobs import claim_job
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Project,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.services.runs.compute import compute_backend_for
from tests.helpers.compute import FakeComputeBackend, install_fake_backend
from tests.helpers.users import editor_access


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


def _local_run(db: Session, status: RunStatus = RunStatus.RUNNING) -> Run:
    """A run on a synced `local`-type backend row, with its job open and unclaimed."""
    project = Project(name="p")
    db.add(project)
    db.commit()

    backend = ComputeBackendRow(name="local", type=BackendType.LOCAL)
    db.add(backend)
    db.commit()

    run = Run(
        id=uuid.uuid4(),
        backend_id=backend.id,
        project_id=project.id,
        workflow="https://example.invalid/wf",
        status=status,
    )
    db.add(run)
    jobs.enqueue(db, "run", run.id, group_key=f"project:{project.id}")
    db.commit()
    db.refresh(run)
    return run


def _load(run_id: uuid.UUID) -> Run:
    with new_session() as fresh:
        row = fresh.get(Run, run_id)
        assert row is not None
        fresh.expunge(row)
        return row


def _hold(db: Session, run: Run) -> None:
    """Claim the run's job under a fake instance, without executing it."""
    db.commit()
    with new_session() as claimer:
        job = claim_job(claimer, kinds=("run",), claimed_by=uuid.uuid4())
    assert job is not None
    assert job.ref_id == run.id


async def test_cancel_running_settles_the_row_and_stops_the_job_only(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert settings_module.settings.is_local is True
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db)
    run.callback_url = "https://example.invalid/hook"
    db.commit()

    outcome = control.cancel_run(db, editor_access(run.project), run)

    assert outcome is not None
    assert outcome.callback is not None
    row = _load(run.id)
    assert row.status == RunStatus.CANCELLED
    assert row.status_reason is None
    assert row.exit_code is None
    assert row.completed_at is not None
    assert fake.cancelled == []

    await control.stop_job(run.id)

    assert fake.cancelled == [str(run.id)]
    assert jobs.open_job(db, "run", run.id) is None


def test_cancel_queued_leaves_started_at_null(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db)
    run.status = RunStatus.QUEUED
    db.commit()

    assert control.cancel_run(db, editor_access(run.project), run) is not None

    row = _load(run.id)
    assert row.status == RunStatus.CANCELLED
    assert row.started_at is None


async def test_cancel_queued_settles_the_row_and_stops_the_job(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db)
    run.status = RunStatus.QUEUED
    db.commit()

    outcome = control.cancel_run(db, editor_access(run.project), run)

    assert outcome is not None
    await control.stop_job(run.id)
    assert fake.cancelled == [str(run.id)]
    assert _load(run.id).status == RunStatus.CANCELLED


def test_cancel_and_follow_up_schedules_nothing_when_the_transition_is_lost(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db)
    with new_session() as other:
        row = other.get(Run, run.id)
        assert row is not None
        row.status = RunStatus.FAILED
        other.commit()
    scheduled: list[tuple[object, ...]] = []

    response = control.cancel_and_follow_up(
        db,
        editor_access(run.project),
        run,
        add_task=lambda *args, **kwargs: scheduled.append(args),
    )

    assert response.message == "Run already finished"
    assert scheduled == []


def test_cancel_and_follow_up_schedules_the_stop_after_a_won_cancel(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db)
    scheduled: list[tuple[object, ...]] = []

    control.cancel_and_follow_up(
        db,
        editor_access(run.project),
        run,
        add_task=lambda *args, **kwargs: scheduled.append(args),
    )

    assert scheduled == [(control.stop_job, run.id)]


def test_cancel_loses_to_a_terminal_write_from_another_session(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db)
    with new_session() as other:
        row = other.get(Run, run.id)
        assert row is not None
        row.status = RunStatus.FAILED
        row.status_reason = "boom"
        other.commit()

    assert control.cancel_run(db, editor_access(run.project), run) is None

    row = _load(run.id)
    assert row.status == RunStatus.FAILED
    assert row.status_reason == "boom"
    assert fake.cancelled == []


async def test_delete_run_in_local_mode_fires_the_backend_delete(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db)
    run_id = run.id

    await control.delete_run(db, editor_access(run.project), run)

    assert fake.deleted == [str(run_id)]


async def test_delete_run_settles_an_active_run_cancelled_and_closes_its_job(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db)
    run_id = run.id

    await control.delete_run(db, editor_access(run.project), run)

    assert db.get(Run, run_id) is None
    assert jobs.open_job(db, "run", run_id) is None


async def test_release_run_settles_an_active_run_and_leaves_the_row(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db)
    run_id = run.id

    await control.release_run(db, run)

    assert fake.deleted == [str(run_id)]
    row = db.get(Run, run_id)
    assert row is not None
    assert row.status == RunStatus.CANCELLED


async def test_stop_job_asks_the_backend_in_server_mode(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db)
    monkeypatch.setattr(settings_module.settings, "mode", "server")

    await control.stop_job(run.id)

    assert fake.cancelled == [str(run.id)]


async def test_stop_job_swallows_a_backend_exception(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db)

    async def _boom(job_id: str, workdir: str) -> None:
        msg = "cluster unreachable"
        raise RuntimeError(msg)

    monkeypatch.setattr(fake, "cancel", _boom)

    await control.stop_job(run.id)


async def test_stop_job_on_a_vanished_job_returns_quietly(
    app: FastAPI,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db)

    async def _gone(job_id: str, workdir: str) -> None:
        raise NotFoundError(job_id)

    monkeypatch.setattr(fake, "cancel", _gone)

    with caplog.at_level(logging.DEBUG, logger=control.logger.name):
        await control.stop_job(run.id)

    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_cancel_of_an_unclaimed_queued_run_settles_it_and_schedules_the_stop(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db, RunStatus.QUEUED)
    run.callback_url = "https://example.invalid/hook"
    db.commit()
    scheduled: list[tuple[object, ...]] = []

    response = control.cancel_and_follow_up(
        db,
        editor_access(run.project),
        run,
        add_task=lambda *args, **kwargs: scheduled.append(args),
    )

    assert response.message == "Run cancelled"
    assert _load(run.id).status == RunStatus.CANCELLED
    assert jobs.open_job(db, "run", run.id) is None
    assert [task[0] for task in scheduled] == [
        control.stop_job,
        control.send_pending,
    ]


def test_cancel_of_a_held_run_only_flags_the_job(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db)
    run.callback_url = "https://example.invalid/hook"
    db.commit()
    _hold(db, run)
    scheduled: list[tuple[object, ...]] = []

    response = control.cancel_and_follow_up(
        db,
        editor_access(run.project),
        run,
        add_task=lambda *args, **kwargs: scheduled.append(args),
    )

    assert response.message == "Run cancellation requested"
    assert scheduled == []
    assert fake.cancelled == []
    assert _load(run.id).status == RunStatus.RUNNING
    job = jobs.open_job(db, "run", run.id)
    assert job is not None
    assert job.cancel_requested is True
    outcome = control.cancel_run(db, editor_access(run.project), run)
    assert outcome == control.CancelOutcome(None, settled=False)


def test_cancel_of_a_run_with_an_expired_lease_settles_it(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db)
    _hold(db, run)
    job = jobs.open_job(db, "run", run.id)
    assert job is not None
    job.lease_until = job.created_at
    db.commit()

    outcome = control.cancel_run(db, editor_access(run.project), run)

    assert outcome is not None
    assert outcome.settled is True
    assert _load(run.id).status == RunStatus.CANCELLED


def test_cancel_of_a_terminal_run_is_a_no_op(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db, RunStatus.COMPLETED)
    assert jobs.mark_done(db, "run", run.id)
    db.commit()
    scheduled: list[tuple[object, ...]] = []

    response = control.cancel_and_follow_up(
        db,
        editor_access(run.project),
        run,
        add_task=lambda *args, **kwargs: scheduled.append(args),
    )

    assert response.message == "Run already finished"
    assert scheduled == []
    assert fake.cancelled == []
    assert _load(run.id).status == RunStatus.COMPLETED


async def test_stop_job_on_an_inactive_backend_row_is_a_logged_no_op(
    app: FastAPI,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run = _local_run(db)
    run.backend.is_active = False
    db.commit()

    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    monkeypatch.setattr(control, "compute_backend_for", compute_backend_for)

    with caplog.at_level(logging.DEBUG, logger=control.logger.name):
        await control.stop_job(run.id)

    assert fake.cancelled == []
    assert "Backend cancel failed" in caplog.text
