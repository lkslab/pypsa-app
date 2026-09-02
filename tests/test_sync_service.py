"""Unit tests for the background run-sync poller and its state machine.

sync_run_from_job reconciles a Run against a Snakedispatch job dict; the tests
drive it directly. sync_non_terminal_runs polls every backend, so the registry
and its clients are mocked rather than reaching a real Snakedispatch.
"""

import uuid
from datetime import datetime
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
    UserRole,
)
from pypsa_app.backend.services import sync as sync_module
from pypsa_app.backend.services.callback import PendingCallback
from pypsa_app.backend.services.snakedispatch import SnakedispatchError


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


def add_user(db: Session) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=UserRole.USER)
    db.add(user)
    db.commit()
    return user


def add_backend(db: Session) -> SnakedispatchBackend:
    name = f"b-{uuid.uuid4().hex[:6]}"
    backend = SnakedispatchBackend(name=name, url=f"http://{name}.invalid")
    db.add(backend)
    db.commit()
    return backend


def add_run(
    db: Session,
    *,
    status: RunStatus = RunStatus.RUNNING,
    callback_url: str | None = None,
    backend_id: uuid.UUID | None = None,
) -> Run:
    owner = add_user(db)
    if backend_id is None:
        backend_id = add_backend(db).id
    run_id = uuid.uuid4()
    run = Run(
        id=run_id,
        snakedispatch_job_id=run_id,
        user_id=owner.id,
        backend_id=backend_id,
        workflow="pypsa-eur",
        status=status,
        callback_url=callback_url,
    )
    db.add(run)
    db.commit()
    return run


# --- sync_run_from_job ----------------------------------------------------


def test_sync_syncs_fields_and_coerces_datetimes(app: FastAPI, db: Session) -> None:
    run = add_run(db, status=RunStatus.RUNNING)
    job = {
        "status": "RUNNING",
        "git_ref": "main",
        "git_sha": "abc123",
        "exit_code": 0,
        "started_at": "2024-01-02T03:04:05",
        "completed_at": "2024-01-02T03:10:00",
        "total_job_count": 12,
        "jobs_finished": 3,
    }

    callback_due = sync_module.sync_run_from_job(run, job, db)

    assert callback_due is False
    assert run.git_ref == "main"
    assert run.git_sha == "abc123"
    assert run.total_job_count == 12
    assert run.jobs_finished == 3
    # ISO strings are parsed to datetimes so SQLite's DateTime accepts them.
    assert isinstance(run.started_at, datetime)
    assert run.started_at == datetime(2024, 1, 2, 3, 4, 5)
    assert isinstance(run.completed_at, datetime)


def test_sync_unparsable_datetime_becomes_none(app: FastAPI, db: Session) -> None:
    run = add_run(db, status=RunStatus.RUNNING)

    sync_module.sync_run_from_job(run, {"started_at": "not-a-date"}, db)

    assert run.started_at is None


def test_sync_completed_goes_straight_to_completed(app: FastAPI, db: Session) -> None:
    run = add_run(db, status=RunStatus.RUNNING)

    callback_due = sync_module.sync_run_from_job(run, {"status": "COMPLETED"}, db)

    assert callback_due is True
    assert run.status == RunStatus.COMPLETED


def test_sync_plain_status_change_to_failed(app: FastAPI, db: Session) -> None:
    run = add_run(db, status=RunStatus.RUNNING)

    callback_due = sync_module.sync_run_from_job(run, {"status": "FAILED"}, db)

    assert callback_due is True
    assert run.status == RunStatus.FAILED


def test_sync_unknown_status_is_ignored(app: FastAPI, db: Session) -> None:
    run = add_run(db, status=RunStatus.RUNNING)

    callback_due = sync_module.sync_run_from_job(run, {"status": "GARBAGE"}, db)

    assert callback_due is False
    assert run.status == RunStatus.RUNNING


def test_sync_missing_status_leaves_run_unchanged(app: FastAPI, db: Session) -> None:
    run = add_run(db, status=RunStatus.RUNNING)

    callback_due = sync_module.sync_run_from_job(run, {}, db)

    assert callback_due is False
    assert run.status == RunStatus.RUNNING


def test_sync_no_callback_when_already_terminal(app: FastAPI, db: Session) -> None:
    """A run already terminal does not re-fire the callback on a repeat poll."""
    run = add_run(db, status=RunStatus.FAILED)

    callback_due = sync_module.sync_run_from_job(run, {"status": "FAILED"}, db)

    assert callback_due is False


def test_sync_no_callback_on_terminal_status_change(app: FastAPI, db: Session) -> None:
    """A run flipping between terminal statuses fires no second callback."""
    run = add_run(db, status=RunStatus.FAILED)

    callback_due = sync_module.sync_run_from_job(run, {"status": "ERROR"}, db)

    assert callback_due is False
    assert run.status == RunStatus.CRASHED


# --- sync_non_terminal_runs -----------------------------------------------


def _patch_clients(monkeypatch: pytest.MonkeyPatch, mapping: dict) -> None:
    monkeypatch.setattr(sync_module.backend_registry, "all_clients", lambda: mapping)


def test_poll_advances_run_and_produces_callback(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = add_backend(db)
    run = add_run(
        db,
        status=RunStatus.RUNNING,
        backend_id=backend.id,
        callback_url="http://listener.invalid/hook",
    )
    client = Mock()
    client.get_job.return_value = {"status": "COMPLETED"}
    _patch_clients(monkeypatch, {backend.id: client})

    callbacks = sync_module.sync_non_terminal_runs()

    client.get_job.assert_called_once_with(str(run.snakedispatch_job_id))
    assert len(callbacks) == 1
    assert isinstance(callbacks[0], PendingCallback)
    assert callbacks[0].url == "http://listener.invalid/hook"
    assert callbacks[0].payload["status"] == "COMPLETED"
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.COMPLETED


def test_poll_completed_run_fires_callback_once(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The completing poll yields one callback; the run is then never re-polled."""
    backend = add_backend(db)
    run = add_run(
        db,
        status=RunStatus.RUNNING,
        backend_id=backend.id,
        callback_url="http://listener.invalid/hook",
    )
    client = Mock()
    client.get_job.return_value = {"status": "COMPLETED"}
    _patch_clients(monkeypatch, {backend.id: client})

    first = sync_module.sync_non_terminal_runs()
    second = sync_module.sync_non_terminal_runs()

    assert len(first) == 1
    assert second == []
    client.get_job.assert_called_once_with(str(run.snakedispatch_job_id))


def test_poll_404_marks_run_error(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = add_backend(db)
    run = add_run(
        db,
        status=RunStatus.RUNNING,
        backend_id=backend.id,
        callback_url="http://listener.invalid/hook",
    )
    client = Mock()
    client.get_job.side_effect = SnakedispatchError(404, "gone")
    _patch_clients(monkeypatch, {backend.id: client})

    callbacks = sync_module.sync_non_terminal_runs()

    assert [cb.payload["status"] for cb in callbacks] == ["CRASHED"]
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.CRASHED


def test_poll_transient_error_leaves_run_unchanged(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = add_backend(db)
    run = add_run(db, status=RunStatus.RUNNING, backend_id=backend.id)
    client = Mock()
    client.get_job.side_effect = SnakedispatchError(503, "unreachable")
    _patch_clients(monkeypatch, {backend.id: client})

    callbacks = sync_module.sync_non_terminal_runs()

    assert callbacks == []
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.RUNNING


def test_poll_commit_failure_suppresses_callbacks(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed batch commit fires no callback for that backend."""
    backend = add_backend(db)
    add_run(
        db,
        status=RunStatus.RUNNING,
        backend_id=backend.id,
        callback_url="http://listener.invalid/hook",
    )
    client = Mock()
    client.get_job.return_value = {"status": "COMPLETED"}
    _patch_clients(monkeypatch, {backend.id: client})

    poll_session = new_session()
    monkeypatch.setattr(
        poll_session, "commit", Mock(side_effect=RuntimeError("commit boom"))
    )
    monkeypatch.setattr(sync_module, "new_session", lambda: poll_session)

    callbacks = sync_module.sync_non_terminal_runs()

    assert callbacks == []


def test_poll_no_non_terminal_runs_returns_empty(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = add_backend(db)
    add_run(db, status=RunStatus.COMPLETED, backend_id=backend.id)
    client = Mock()
    _patch_clients(monkeypatch, {backend.id: client})

    callbacks = sync_module.sync_non_terminal_runs()

    assert callbacks == []
    client.get_job.assert_not_called()


def test_poll_skips_non_terminal_runs_with_no_job_id_yet(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A flow-created HPC run starts with no Snakedispatch job id.

    Polling it by ``str(None)`` would 404 it straight into CRASHED before the
    owning flow ever gets a chance to submit and poll it itself.
    """
    backend = add_backend(db)
    run = add_run(db, status=RunStatus.QUEUED, backend_id=backend.id)
    run.snakedispatch_job_id = None
    db.commit()
    client = Mock()
    _patch_clients(monkeypatch, {backend.id: client})

    callbacks = sync_module.sync_non_terminal_runs()

    assert callbacks == []
    client.get_job.assert_not_called()
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.QUEUED
