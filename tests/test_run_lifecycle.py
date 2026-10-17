"""The run execution lifecycle, on the paths reachable without a live backend.

Create validation (503/403/400) and cancel/delete short-circuit before any
backend call, so they run against a bare app. The submit and cancel happy
paths need a client, so the registry is mocked rather than reaching a backend.
"""

import uuid
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend import jobs
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Project,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.runs import backend_registry
from pypsa_app.backend.services.runs.compute import ComputeError
from pypsa_app.backend.tasks import run_job
from runner.models import JobStatusResponse
from tests.helpers.compute import FakeComputeBackend
from tests.helpers.git import mark_checkout
from tests.helpers.jobs import drain_jobs
from tests.helpers.users import add_project, add_user, admin_user, authenticate_as


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((runs_router, "/runs"))


def add_backend(
    db: Session, name: str = "local", *, type_: BackendType = BackendType.SLURM_SSH
) -> ComputeBackendRow:
    b = ComputeBackendRow(name=name, type=type_)
    db.add(b)
    db.commit()
    return b


def add_pinned_project(db: Session, workflow_url: str) -> Project:
    """A provisioned project pinned to ``workflow_url``, with a marker clone on disk.

    Only ``has_workflow``'s presence check needs satisfying here, not a
    real git repository: the mocked client never touches the local tree.
    """
    project = Project(name="p", workflow_url=workflow_url, workflow_sha="a" * 40)
    db.add(project)
    db.commit()
    mark_checkout(project_dir(project))
    return project


def add_run(
    db: Session,
    project: Project,
    *,
    status: RunStatus = RunStatus.COMPLETED,
) -> Run:
    run_id = uuid.uuid4()
    run = Run(
        id=run_id,
        backend_id=add_backend(db, f"b-{uuid.uuid4().hex[:6]}").id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=status,
    )
    db.add(run)
    db.commit()
    return run


# --- create validation ---------------------------------------------------


def test_create_without_any_backend_is_503(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    res = TestClient(app).post("/runs/", json={"project_id": str(project.id)})

    assert res.status_code == 503


def test_create_with_unknown_backend_id_is_403(app: FastAPI, db: Session) -> None:
    add_backend(db)
    project = add_project(db, admin_user(db))

    res = TestClient(app).post(
        "/runs/",
        json={
            "project_id": str(project.id),
            "backend_id": str(uuid.uuid4()),
        },
    )

    assert res.status_code == 403


def test_create_with_multiple_backends_and_no_id_is_400(
    app: FastAPI, db: Session
) -> None:
    add_backend(db, "one")
    add_backend(db, "two")
    project = add_project(db, admin_user(db))

    res = TestClient(app).post("/runs/", json={"project_id": str(project.id)})

    assert res.status_code == 400


def test_create_submits_through_the_mocked_client(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The route only inserts the QUEUED row and its job; the backend is
    reached once a worker executes the job, through ``compute_backend_for``."""
    backend = add_backend(db, type_=BackendType.LOCAL)
    app.state.backend_registry.register(backend)
    project = add_pinned_project(db, "https://github.com/PyPSA/pypsa-eur")
    client = FakeComputeBackend(
        [JobStatusResponse(job_id="ignored", state="exited", exit_code=0)]
    )
    monkeypatch.setattr(run_job, "compute_backend_for", lambda _backend: client)

    res = TestClient(app).post(
        "/runs/",
        json={
            "project_id": str(project.id),
            "backend_id": str(backend.id),
        },
    )

    assert res.status_code == 201
    body = res.json()
    assert body["status"] == "QUEUED"
    run_id = uuid.UUID(body["id"])
    assert client.created == []
    with new_session() as fresh:
        job = jobs.open_job(fresh, "run", run_id)
        assert job is not None
        assert job.group_key == f"project:{project.id}"
        assert job.claimed_by is None

    assert drain_jobs(kinds=("run",)) == 1

    with new_session() as fresh:
        row = fresh.get(Run, run_id)
        assert row is not None
        assert row.status is RunStatus.COMPLETED
    # The backend is keyed by whatever job id the caller picks, so the
    # run body submits under the run's own id rather than one the
    # (mocked) backend hands back.
    assert [job_id for job_id, _spec in client.created] == [str(run_id)]


# --- cancel ---------------------------------------------------------------


def test_cancel_marks_cancelled_when_backend_reports_conflict(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 404/409 from the backend still leaves the record cancelled."""
    project = add_project(db, admin_user(db))
    run = add_run(db, project, status=RunStatus.RUNNING)
    client = Mock()
    client.cancel.side_effect = ComputeError(409, "already gone")
    monkeypatch.setattr(backend_registry, "compute_backend_for", lambda _row: client)

    res = TestClient(app).post(f"/runs/{run.id}/cancel")

    assert res.status_code == 200
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.CANCELLED


def test_cancel_of_an_already_failed_run_keeps_it_failed_and_stops_nothing(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project, status=RunStatus.FAILED)
    run.status_reason = "boom"
    db.commit()
    client = Mock()
    monkeypatch.setattr(backend_registry, "compute_backend_for", lambda _row: client)

    res = TestClient(app).post(f"/runs/{run.id}/cancel")

    assert res.status_code == 200
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.FAILED
        assert row.status_reason == "boom"
    client.cancel.assert_not_called()


def test_cancel_unknown_run_is_404(app: FastAPI, db: Session) -> None:
    res = TestClient(app).post(f"/runs/{uuid.uuid4()}/cancel")

    assert res.status_code == 404


def test_cancel_other_users_run_is_404(app: FastAPI, db: Session) -> None:
    project = add_project(db, add_user(db))
    run = add_run(db, project, status=RunStatus.RUNNING)
    authenticate_as(app, add_user(db))

    res = TestClient(app).post(f"/runs/{run.id}/cancel")

    assert res.status_code == 404


# --- delete ---------------------------------------------------------------


def test_delete_removes_the_row(app: FastAPI, db: Session) -> None:
    """With no client registered, remote cleanup is skipped and the row goes."""
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    run_id = run.id

    res = TestClient(app).delete(f"/runs/{run_id}")

    assert res.status_code == 200
    with new_session() as fresh:
        assert fresh.get(Run, run_id) is None


def test_delete_unknown_run_is_404(app: FastAPI, db: Session) -> None:
    res = TestClient(app).delete(f"/runs/{uuid.uuid4()}")

    assert res.status_code == 404


def test_delete_other_users_run_is_404(app: FastAPI, db: Session) -> None:
    project = add_project(db, add_user(db))
    run = add_run(db, project)
    authenticate_as(app, add_user(db))

    res = TestClient(app).delete(f"/runs/{run.id}")

    assert res.status_code == 404
