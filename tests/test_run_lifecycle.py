"""The run execution lifecycle, on the paths reachable without a live backend.

Create validation (503/403/400) and cancel/delete short-circuit before any
Snakedispatch call, so they run against a bare app. The submit and cancel happy
paths need a client, so the registry is mocked rather than reaching a backend.
"""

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
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
    UserRole,
    Visibility,
)
from pypsa_app.backend.services import backend_registry as registry_module
from pypsa_app.backend.services.snakedispatch import SnakedispatchError
from pypsa_app.backend.tasks import import_run_outputs_task


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((runs_router, "/runs"))


@pytest.fixture
def demo_app(app_factory) -> FastAPI:
    return app_factory((runs_router, "/runs"), demo_mode=True)


def add_user(db: Session, role: UserRole = UserRole.USER) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role)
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


def add_run(
    db: Session,
    owner: User,
    *,
    status: RunStatus = RunStatus.COMPLETED,
    visibility: Visibility = Visibility.PRIVATE,
) -> Run:
    run = Run(
        job_id=uuid.uuid4(),
        user_id=owner.id,
        backend_id=add_backend(db, f"b-{uuid.uuid4().hex[:6]}").id,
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
    res = TestClient(app).post("/runs/", json={"workflow": "pypsa-eur"})

    assert res.status_code == 503


def test_create_with_unknown_backend_id_is_403(app: FastAPI, db: Session) -> None:
    add_backend(db)

    res = TestClient(app).post(
        "/runs/", json={"workflow": "pypsa-eur", "backend_id": str(uuid.uuid4())}
    )

    assert res.status_code == 403


def test_create_with_multiple_backends_and_no_id_is_400(
    app: FastAPI, db: Session
) -> None:
    add_backend(db, "one")
    add_backend(db, "two")

    res = TestClient(app).post("/runs/", json={"workflow": "pypsa-eur"})

    assert res.status_code == 400


def test_create_submits_through_the_mocked_client(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = add_backend(db)
    job_id = uuid.uuid4()
    client = Mock()
    client.submit_job.return_value = {"job_id": str(job_id), "status": "PENDING"}
    monkeypatch.setattr(
        registry_module.backend_registry, "require_client", lambda _bid: client
    )

    res = TestClient(app).post(
        "/runs/", json={"workflow": "pypsa-eur", "backend_id": str(backend.id)}
    )

    assert res.status_code == 201
    body = res.json()
    assert body["id"] == str(job_id)
    assert body["status"] == "PENDING"
    client.submit_job.assert_called_once()
    with new_session() as fresh:
        assert fresh.get(Run, job_id) is not None


# --- cancel ---------------------------------------------------------------


def test_cancel_marks_cancelled_when_backend_reports_conflict(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 404/409 from the backend still settles the record locally."""
    run = add_run(db, admin_user(db), status=RunStatus.RUNNING)
    client = Mock()
    client.cancel_job.side_effect = SnakedispatchError(409, "already gone")
    monkeypatch.setattr(
        registry_module.backend_registry, "require_client", lambda _bid: client
    )

    res = TestClient(app).post(f"/runs/{run.job_id}/cancel")

    assert res.status_code == 200
    with new_session() as fresh:
        assert fresh.get(Run, run.job_id).status == RunStatus.CANCELLED


def test_cancel_unknown_run_is_404(app: FastAPI, db: Session) -> None:
    res = TestClient(app).post(f"/runs/{uuid.uuid4()}/cancel")

    assert res.status_code == 404


def test_cancel_other_users_private_run_is_404(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_user(db), status=RunStatus.RUNNING)
    authenticate_as(app, add_user(db))

    res = TestClient(app).post(f"/runs/{run.job_id}/cancel")

    assert res.status_code == 404


# --- delete ---------------------------------------------------------------


def test_delete_removes_the_row(app: FastAPI, db: Session) -> None:
    """With no client registered, remote cleanup is skipped and the row goes."""
    run = add_run(db, admin_user(db))
    job_id = run.job_id

    res = TestClient(app).delete(f"/runs/{job_id}")

    assert res.status_code == 200
    with new_session() as fresh:
        assert fresh.get(Run, job_id) is None


def test_delete_unknown_run_is_404(app: FastAPI, db: Session) -> None:
    res = TestClient(app).delete(f"/runs/{uuid.uuid4()}")

    assert res.status_code == 404


def test_delete_other_users_private_run_is_404(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_user(db))
    authenticate_as(app, add_user(db))

    res = TestClient(app).delete(f"/runs/{run.job_id}")

    assert res.status_code == 404


# --- log streaming, demo mode --------------------------------------------


def test_demo_logs_serve_the_fixture_file(
    demo_app: FastAPI, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "pypsa_demo_run_logs.txt").write_text("demo log line\n")
    with new_session() as session:
        run = add_run(session, admin_user(session))
        job_id = run.job_id

    res = TestClient(demo_app).get(f"/runs/{job_id}/logs", params={"format": "text"})

    assert res.status_code == 200
    assert "demo log line" in res.text


def test_demo_logs_wait_message_before_the_run_starts(demo_app: FastAPI) -> None:
    with new_session() as session:
        run = add_run(session, admin_user(session), status=RunStatus.PENDING)
        job_id = run.job_id

    res = TestClient(demo_app).get(f"/runs/{job_id}/logs", params={"format": "text"})

    assert res.status_code == 200
    assert "Waiting for logs" in res.text


# --- output import task ---------------------------------------------------


def test_import_task_no_ops_when_run_is_not_uploading(
    app: FastAPI, db: Session
) -> None:
    """The status guard: an import only runs for a run left in UPLOADING."""
    run = add_run(db, admin_user(db), status=RunStatus.RUNNING)

    # self is unused by the task body; the in-memory queue leaves it unbound.
    import_run_outputs_task(None, job_id=str(run.job_id))

    with new_session() as fresh:
        assert fresh.get(Run, run.job_id).status == RunStatus.RUNNING
