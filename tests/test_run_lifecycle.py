"""The run execution lifecycle, on the paths reachable without a live backend.

Create validation (503/403/400) and cancel/delete short-circuit before any
Snakedispatch call, so they run against a bare app. The submit and cancel happy
paths need a client, so the registry is mocked rather than reaching a backend.
"""

import time
import uuid
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Project,
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
    UserRole,
    UserStatus,
    Visibility,
)
from pypsa_app.backend.services.compute import ComputeError
from pypsa_app.backend.services.project_workdir import project_dir
from pypsa_app.backend.tasks import run_flow
from snakedispatch.models import JobStatusResponse


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((runs_router, "/runs"))


def add_user(
    db: Session,
    role: UserRole = UserRole.MEMBER,
    status: UserStatus = UserStatus.ACTIVE,
) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role, status=status)
    db.add(user)
    db.commit()
    return user


def admin_user(db: Session) -> User:
    return db.scalar(select(User).where(User.username == "system"))


def add_backend(db: Session, name: str = "local") -> SnakedispatchBackend:
    b = SnakedispatchBackend(name=name, url=f"http://{name}.invalid")
    db.add(b)
    db.commit()
    return b


def add_project(db: Session, owner: User) -> Project:
    project = Project(user_id=owner.id, name="p")
    db.add(project)
    db.commit()
    return project


def add_pinned_project(db: Session, owner: User, workflow_url: str) -> Project:
    """A provisioned project pinned to ``workflow_url``, with a marker clone on disk.

    Only ``has_workflow_clone``'s presence check needs satisfying here, not a
    real git repository: the mocked client never touches the local tree.
    """
    project = Project(user_id=owner.id, name="p", workflow_url=workflow_url)
    db.add(project)
    db.commit()
    (project_dir(project) / ".git").mkdir(parents=True, exist_ok=True)
    return project


def add_run(
    db: Session,
    owner: User,
    *,
    status: RunStatus = RunStatus.COMPLETED,
    visibility: Visibility = Visibility.PRIVATE,
    project_id: uuid.UUID | None = None,
) -> Run:
    run_id = uuid.uuid4()
    run = Run(
        id=run_id,
        user_id=owner.id,
        backend_id=add_backend(db, f"b-{uuid.uuid4().hex[:6]}").id,
        project_id=project_id,
        workflow="pypsa-eur",
        status=status,
        visibility=visibility,
    )
    db.add(run)
    db.commit()
    return run


def authenticate_as(app: FastAPI, user: User) -> None:
    user_id = user.id

    async def _override() -> User:
        with new_session() as session:
            return session.get(User, user_id)

    app.dependency_overrides[get_current_user_optional] = _override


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


@pytest.mark.prefect
def test_create_submits_through_the_mocked_client(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row's id is the wrapper flow's own run id; the submitted payload
    only lands on the row once the flow itself submits, in the background,
    through ``compute_backend_for`` rather than the route."""
    backend = add_backend(db)
    project = add_pinned_project(
        db, admin_user(db), "https://github.com/PyPSA/pypsa-eur"
    )
    client = Mock()
    client.create.return_value = JobStatusResponse(
        job_id="ignored", state="exited", exit_code=0
    )
    monkeypatch.setattr(run_flow, "compute_backend_for", lambda _backend: client)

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

    row = None
    for _ in range(100):
        with new_session() as fresh:
            row = fresh.get(Run, run_id)
        if row is not None and row.status is RunStatus.COMPLETED:
            break
        time.sleep(0.05)

    assert row is not None
    # The launcher is keyed by whatever job id the caller picks, so the
    # wrapper flow submits under the run's own id rather than one the
    # (mocked) launcher hands back.
    assert client.create.call_args.args[0] == str(run_id)
    client.create.assert_called_once()


# --- cancel ---------------------------------------------------------------


def test_cancel_marks_cancelled_when_backend_reports_conflict(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 404/409 from the backend still settles the record locally."""
    run = add_run(db, admin_user(db), status=RunStatus.RUNNING)
    client = Mock()
    client.cancel.side_effect = ComputeError(409, "already gone")
    monkeypatch.setattr(
        app.state.backend_registry, "require_backend", lambda _bid: client
    )

    res = TestClient(app).post(f"/runs/{run.id}/cancel")

    assert res.status_code == 200
    with new_session() as fresh:
        assert fresh.get(Run, run.id).status == RunStatus.CANCELLED


def test_cancel_unknown_run_is_404(app: FastAPI, db: Session) -> None:
    res = TestClient(app).post(f"/runs/{uuid.uuid4()}/cancel")

    assert res.status_code == 404


# --- get sync -------------------------------------------------------------


def test_cancel_other_users_private_run_is_404(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_user(db), status=RunStatus.RUNNING)
    authenticate_as(app, add_user(db))

    res = TestClient(app).post(f"/runs/{run.id}/cancel")

    assert res.status_code == 404


# --- delete ---------------------------------------------------------------


def test_delete_removes_the_row(app: FastAPI, db: Session) -> None:
    """With no client registered, remote cleanup is skipped and the row goes."""
    run = add_run(db, admin_user(db))
    run_id = run.id

    res = TestClient(app).delete(f"/runs/{run_id}")

    assert res.status_code == 200
    with new_session() as fresh:
        assert fresh.get(Run, run_id) is None


def test_delete_unknown_run_is_404(app: FastAPI, db: Session) -> None:
    res = TestClient(app).delete(f"/runs/{uuid.uuid4()}")

    assert res.status_code == 404


def test_delete_other_users_private_run_is_404(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_user(db))
    authenticate_as(app, add_user(db))

    res = TestClient(app).delete(f"/runs/{run.id}")

    assert res.status_code == 404
