"""`services.runs.control`'s best-effort compute-backend courtesy call, and
the guard that skips it for a run on the `local` sentinel in server mode.

Server mode's local sentinel executes in the worker container, not this API
process: cancelling or deleting by a stale pid here could hit an unrelated
process on this host, so `cancel_run`/`delete_run` still settle the row and
fire the Prefect cancel, but skip the backend call for that one case. Local
mode's own local run has no such split (the API process is the one running
the flow), so both calls still fire there.
"""

import pytest
from fastapi import FastAPI
from prefect.client.orchestration import get_client
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.models import (
    BackendType,
    Project,
    Run,
    RunStatus,
    SnakedispatchBackend,
)
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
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

    backend = SnakedispatchBackend(name="local", type=BackendType.LOCAL, url=None)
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


def test_cancel_run_in_local_mode_fires_both_the_backend_and_prefect_cancel(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert settings_module.settings.is_local is True
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    registry = app.state.backend_registry
    run = _local_run(db, registry)

    control.cancel_run(db, run, registry)

    assert fake.cancelled == [str(run.id)]
    assert _flow_run_state_type(run.id) == "CANCELLING"
    db.refresh(run)
    assert run.status == RunStatus.CANCELLED


def test_delete_run_in_local_mode_fires_the_backend_delete(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    registry = app.state.backend_registry
    run = _local_run(db, registry)
    run_id = run.id

    control.delete_run(db, run, registry)

    assert fake.deleted == [str(run_id)]


def test_cancel_run_on_the_local_sentinel_in_server_mode_skips_the_backend_call(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    registry = app.state.backend_registry
    run = _local_run(db, registry)
    monkeypatch.setattr(settings_module.settings, "mode", "server")

    control.cancel_run(db, run, registry)

    assert fake.cancelled == []
    assert _flow_run_state_type(run.id) == "CANCELLING"
    db.refresh(run)
    assert run.status == RunStatus.CANCELLED


def test_delete_run_on_the_local_sentinel_in_server_mode_skips_the_backend_call(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    registry = app.state.backend_registry
    run = _local_run(db, registry)
    monkeypatch.setattr(settings_module.settings, "mode", "server")

    control.delete_run(db, run, registry)

    assert fake.deleted == []


def test_cancel_run_on_a_non_local_backend_in_server_mode_still_calls_it(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the local sentinel is skipped; a real launcher or slurm-ssh
    backend's courtesy call still fires in server mode."""
    fake = install_fake_backend(monkeypatch, FakeComputeBackend())
    registry = app.state.backend_registry
    run = _local_run(db, registry)
    run.backend.type = BackendType.LAUNCHER
    db.commit()
    monkeypatch.setattr(settings_module.settings, "mode", "server")

    control.cancel_run(db, run, registry)

    assert fake.cancelled == [str(run.id)]
