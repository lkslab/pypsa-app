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

import pypsa_app.backend.tasks as tasks_module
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
    import_networks: object = None,
    callback_url: str | None = None,
    backend_id: uuid.UUID | None = None,
) -> Run:
    owner = add_user(db)
    if backend_id is None:
        backend_id = add_backend(db).id
    run = Run(
        job_id=uuid.uuid4(),
        user_id=owner.id,
        backend_id=backend_id,
        workflow="pypsa-eur",
        status=status,
        import_networks=import_networks,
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

    fire_callback = sync_module.sync_run_from_job(run, job, db)

    assert fire_callback is False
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


def test_sync_completed_with_import_enqueues_upload(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """COMPLETED with import_networks set flips to UPLOADING and queues import."""
    run = add_run(db, status=RunStatus.RUNNING, import_networks=["net"])
    apply_async = Mock()
    monkeypatch.setattr(
        tasks_module.import_run_outputs_task, "apply_async", apply_async
    )

    fire_callback = sync_module.sync_run_from_job(run, {"status": "COMPLETED"}, db)

    assert fire_callback is False
    assert run.status == RunStatus.UPLOADING
    apply_async.assert_called_once_with(kwargs={"job_id": str(run.job_id)})


def test_sync_completed_after_import_already_triggered(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run already in UPLOADING settles to COMPLETED without re-enqueuing."""
    run = add_run(db, status=RunStatus.UPLOADING, import_networks=["net"])
    apply_async = Mock()
    monkeypatch.setattr(
        tasks_module.import_run_outputs_task, "apply_async", apply_async
    )

    fire_callback = sync_module.sync_run_from_job(run, {"status": "COMPLETED"}, db)

    assert fire_callback is True
    assert run.status == RunStatus.COMPLETED
    apply_async.assert_not_called()


def test_sync_completed_without_import_goes_straight_to_completed(
    app: FastAPI, db: Session
) -> None:
    run = add_run(db, status=RunStatus.RUNNING, import_networks=None)

    fire_callback = sync_module.sync_run_from_job(run, {"status": "COMPLETED"}, db)

    assert fire_callback is True
    assert run.status == RunStatus.COMPLETED


def test_sync_plain_status_change_to_failed(app: FastAPI, db: Session) -> None:
    run = add_run(db, status=RunStatus.RUNNING)

    fire_callback = sync_module.sync_run_from_job(run, {"status": "FAILED"}, db)

    assert fire_callback is True
    assert run.status == RunStatus.FAILED


def test_sync_unknown_status_is_ignored(app: FastAPI, db: Session) -> None:
    run = add_run(db, status=RunStatus.RUNNING)

    fire_callback = sync_module.sync_run_from_job(run, {"status": "GARBAGE"}, db)

    assert fire_callback is False
    assert run.status == RunStatus.RUNNING


def test_sync_missing_status_leaves_run_unchanged(app: FastAPI, db: Session) -> None:
    run = add_run(db, status=RunStatus.RUNNING)

    fire_callback = sync_module.sync_run_from_job(run, {}, db)

    assert fire_callback is False
    assert run.status == RunStatus.RUNNING


def test_sync_no_callback_when_already_terminal(app: FastAPI, db: Session) -> None:
    """A run already terminal does not re-fire the callback on a repeat poll."""
    run = add_run(db, status=RunStatus.FAILED)

    fire_callback = sync_module.sync_run_from_job(run, {"status": "FAILED"}, db)

    assert fire_callback is False


# --- sync_non_terminal_runs -----------------------------------------------


def _patch_clients(monkeypatch: pytest.MonkeyPatch, mapping: dict) -> None:
    monkeypatch.setattr(
        sync_module.backend_registry, "all_clients", lambda: mapping
    )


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

    client.get_job.assert_called_once_with(str(run.job_id))
    assert len(callbacks) == 1
    assert isinstance(callbacks[0], PendingCallback)
    assert callbacks[0].url == "http://listener.invalid/hook"
    assert callbacks[0].payload["status"] == "COMPLETED"
    with new_session() as fresh:
        assert fresh.get(Run, run.job_id).status == RunStatus.COMPLETED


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

    assert [cb.payload["status"] for cb in callbacks] == ["ERROR"]
    with new_session() as fresh:
        assert fresh.get(Run, run.job_id).status == RunStatus.ERROR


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
        assert fresh.get(Run, run.job_id).status == RunStatus.RUNNING


def test_poll_skips_settled_but_non_terminal_run(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """UPLOADING is settled at the backend, so the poller never re-polls it."""
    backend = add_backend(db)
    add_run(db, status=RunStatus.UPLOADING, backend_id=backend.id)
    client = Mock()
    _patch_clients(monkeypatch, {backend.id: client})

    callbacks = sync_module.sync_non_terminal_runs()

    assert callbacks == []
    client.get_job.assert_not_called()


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
