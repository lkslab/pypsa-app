"""`services.runs.control`: cancel settles the row first, `stop_job` and
`stop_cancelled_run` are the best-effort follow-up.

Server mode's local sentinel executes in the worker container, not this API
process, so stopping or deleting by a stale pid here could hit an unrelated
process on this host. Both skip the backend call for that one case. Local
mode's own local run has no such split, so the calls still fire there.
"""

import logging
import uuid

import pytest
from fastapi import FastAPI
from prefect.client.orchestration import get_client
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Project,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.backend.services.runs.compute import JobNotFoundError
from pypsa_app.backend.tasks import run_flow
from tests.helpers.compute import FakeComputeBackend, install_fake_backend
from tests.helpers.flows import new_flow_run

pytestmark = pytest.mark.prefect


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


def _local_run(db: Session, registry: BackendRegistry) -> Run:
    """A RUNNING run on a registered `local`-type backend, id'd by a real,
    never-executed flow run so the Prefect cancel has something to act on."""
    project = Project(name="p")
    db.add(project)
    db.commit()

    backend = ComputeBackendRow(name="local", type=BackendType.LOCAL)
    db.add(backend)
    db.commit()
    registry.register(backend)

    flow_run = new_flow_run(run_flow.run_workflow_flow)
    run = Run(
        id=flow_run.id,
        backend_id=backend.id,
        project_id=project.id,
        workflow="https://example.invalid/wf",
        status=RunStatus.RUNNING,
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def _flow_run_state_type(run_id) -> str:
    with get_client(sync_client=True) as client:
        flow_run = client.read_flow_run(run_id)
    assert flow_run.state is not None
    return flow_run.state.type.value


def _load(run_id: uuid.UUID) -> Run:
    with new_session() as fresh:
        row = fresh.get(Run, run_id)
        assert row is not None
        fresh.expunge(row)
        return row


def test_cancel_running_settles_the_row_and_stops_the_job_only(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert settings_module.settings.is_local is True
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db, app.state.backend_registry)
    run.callback_url = "https://example.invalid/hook"
    db.commit()

    outcome = control.cancel_run(db, run)

    assert outcome is not None
    assert outcome.callback is not None
    assert outcome.prefect_cancel is False
    row = _load(run.id)
    assert row.status == RunStatus.CANCELLED
    assert row.status_reason is None
    assert row.exit_code is None
    assert row.completed_at is not None
    assert fake.cancelled == []

    control.stop_cancelled_run(run.id, prefect_cancel=outcome.prefect_cancel)

    assert fake.cancelled == [str(run.id)]
    assert _flow_run_state_type(run.id) != "CANCELLING"


def test_cancel_queued_leaves_started_at_null(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db, app.state.backend_registry)
    run.status = RunStatus.QUEUED
    db.commit()

    assert control.cancel_run(db, run) is not None

    row = _load(run.id)
    assert row.status == RunStatus.CANCELLED
    assert row.started_at is None


def test_cancel_queued_also_cancels_the_flow_run(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db, app.state.backend_registry)
    run.status = RunStatus.QUEUED
    db.commit()

    outcome = control.cancel_run(db, run)

    assert outcome is not None
    assert outcome.prefect_cancel is True
    control.stop_cancelled_run(run.id, prefect_cancel=outcome.prefect_cancel)
    assert fake.cancelled == [str(run.id)]
    assert _flow_run_state_type(run.id) == "CANCELLING"
    assert _load(run.id).status == RunStatus.CANCELLED


def test_cancel_and_follow_up_schedules_nothing_when_the_transition_is_lost(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db, app.state.backend_registry)
    with new_session() as other:
        row = other.get(Run, run.id)
        assert row is not None
        row.status = RunStatus.FAILED
        other.commit()
    scheduled: list[tuple[object, ...]] = []

    response = control.cancel_and_follow_up(
        db, run, add_task=lambda *args, **kwargs: scheduled.append(args)
    )

    assert response.message == "Run cancelled"
    assert scheduled == []


def test_cancel_and_follow_up_schedules_the_stop_after_a_won_cancel(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db, app.state.backend_registry)
    scheduled: list[tuple[object, ...]] = []

    control.cancel_and_follow_up(
        db, run, add_task=lambda *args, **kwargs: scheduled.append(args)
    )

    assert scheduled == [(control.stop_cancelled_run, run.id)]


def test_cancel_loses_to_a_terminal_write_from_another_session(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db, app.state.backend_registry)
    with new_session() as other:
        row = other.get(Run, run.id)
        assert row is not None
        row.status = RunStatus.FAILED
        row.status_reason = "boom"
        other.commit()

    assert control.cancel_run(db, run) is None

    row = _load(run.id)
    assert row.status == RunStatus.FAILED
    assert row.status_reason == "boom"
    assert fake.cancelled == []


def test_delete_run_in_local_mode_fires_the_backend_delete(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    registry = app.state.backend_registry
    run = _local_run(db, registry)
    run_id = run.id

    control.delete_run(db, run, registry)

    assert fake.deleted == [str(run_id)]


def test_stop_job_on_the_local_sentinel_in_server_mode_skips_the_backend_call(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db, app.state.backend_registry)
    monkeypatch.setattr(settings_module.settings, "mode", "server")

    control.stop_job(run.id)

    assert fake.cancelled == []


def test_delete_run_on_the_local_sentinel_in_server_mode_skips_the_backend_call(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    registry = app.state.backend_registry
    run = _local_run(db, registry)
    monkeypatch.setattr(settings_module.settings, "mode", "server")

    control.delete_run(db, run, registry)

    assert fake.deleted == []


def test_stop_job_on_a_non_local_backend_in_server_mode_still_calls_it(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Skipping applies only to the local sentinel."""
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db, app.state.backend_registry)
    run.backend.type = BackendType.SLURM_SSH
    db.commit()
    monkeypatch.setattr(settings_module.settings, "mode", "server")

    control.stop_job(run.id)

    assert fake.cancelled == [str(run.id)]


def test_stop_job_swallows_a_backend_exception(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db, app.state.backend_registry)

    def _boom(job_id: str, workdir: str) -> None:
        msg = "cluster unreachable"
        raise RuntimeError(msg)

    monkeypatch.setattr(fake, "cancel", _boom)

    control.stop_job(run.id)


def test_stop_job_on_a_vanished_job_returns_quietly(
    app: FastAPI,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    run = _local_run(db, app.state.backend_registry)

    def _gone(job_id: str, workdir: str) -> None:
        raise JobNotFoundError(404, job_id)

    monkeypatch.setattr(fake, "cancel", _gone)

    with caplog.at_level(logging.DEBUG, logger=control.logger.name):
        control.stop_job(run.id)

    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
