"""HTTP-seam tests for the admin run endpoints, PATCH (owner/visibility) and
DELETE (delete_run_and_remote).

Runs are seeded terminal throughout, so delete_run_and_remote's Prefect-cancel
branch (already covered under the ``prefect`` marker in test_run_routes.py)
never fires here and this module needs no Prefect harness.
"""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Project,
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
    UserRole,
    Visibility,
)


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((admin_router, "/admin"))


def add_user(db: Session, role: UserRole = UserRole.USER) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role)
    db.add(user)
    db.commit()
    return user


def _add_hpc_backend(db: Session) -> SnakedispatchBackend:
    b = SnakedispatchBackend(
        name=f"hpc-{uuid.uuid4().hex[:6]}", url="http://hpc.invalid", is_active=True
    )
    db.add(b)
    db.commit()
    return b


def add_run(
    db: Session,
    owner: User,
    status: RunStatus = RunStatus.COMPLETED,
    # A non-None git_sha is the launcher's own "a job exists" signal (see
    # ``run_queries.delete_run_and_remote``), standing in for the old
    # ``snakedispatch_job_id is not None`` check.
    git_sha: str | None = None,
    project_id: uuid.UUID | None = None,
) -> Run:
    run = Run(
        id=uuid.uuid4(),
        user_id=owner.id,
        backend_id=_add_hpc_backend(db).id,
        project_id=project_id,
        workflow="pypsa-eur",
        status=status,
        visibility=Visibility.PRIVATE,
        git_sha=git_sha,
    )
    db.add(run)
    db.commit()
    return run


def add_project(db: Session, owner: User, visibility: Visibility) -> Project:
    project = Project(user_id=owner.id, name="p", visibility=visibility)
    db.add(project)
    db.commit()
    return project


def authenticate_as(app: FastAPI, user: User) -> None:
    user_id = user.id

    async def _override() -> User:
        with new_session() as session:
            return session.get(User, user_id)

    app.dependency_overrides[get_current_user_optional] = _override


def admin_user(db: Session) -> User:
    return db.scalar(select(User).where(User.username == "system"))


# --- PATCH /admin/runs/{id} -------------------------------------------------


def test_admin_patch_changes_owner_and_visibility_and_detaches_project(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner, Visibility.PRIVATE)
    run = add_run(db, owner)
    run.project_id = project.id
    db.commit()
    new_owner = add_user(db)

    res = TestClient(app).patch(
        f"/admin/runs/{run.id}",
        json={"user_id": str(new_owner.id), "visibility": "public"},
    )

    assert res.status_code == 200, res.text
    db.refresh(run)
    assert run.user_id == new_owner.id
    assert run.visibility == Visibility.PUBLIC
    assert run.project_id is None


def test_admin_patch_unknown_owner_is_400(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_user(db))

    res = TestClient(app).patch(
        f"/admin/runs/{run.id}", json={"user_id": str(uuid.uuid4())}
    )

    assert res.status_code == 400


def test_admin_patch_explicit_null_owner_is_400(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_user(db))

    res = TestClient(app).patch(f"/admin/runs/{run.id}", json={"user_id": None})

    assert res.status_code == 400


def test_admin_patch_unknown_run_is_404(app: FastAPI, db: Session) -> None:
    res = TestClient(app).patch(
        f"/admin/runs/{uuid.uuid4()}", json={"visibility": "public"}
    )

    assert res.status_code == 404


def test_admin_patch_by_plain_user_is_403(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_user(db))
    authenticate_as(app, add_user(db))

    res = TestClient(app).patch(f"/admin/runs/{run.id}", json={"visibility": "public"})

    assert res.status_code == 403


# --- DELETE /admin/runs/{id} -------------------------------------------------


def test_admin_delete_removes_a_terminal_local_run(app: FastAPI, db: Session) -> None:
    run = add_run(db, admin_user(db))
    run_id = run.id

    res = TestClient(app).delete(f"/admin/runs/{run_id}")

    assert res.status_code == 200
    assert res.json()["message"] == "Run removed"
    with new_session() as fresh:
        assert fresh.get(Run, run_id) is None


def test_admin_delete_of_an_hpc_run_calls_delete_job_once(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = add_project(db, admin_user(db), Visibility.PRIVATE)
    run = add_run(db, admin_user(db), git_sha="a" * 40, project_id=project.id)
    calls: list[str] = []

    class _StubClient:
        def delete(self, jid: str, workdir: str) -> None:
            calls.append(jid)

    monkeypatch.setattr(
        app.state.backend_registry, "get_backend", lambda _backend_id: _StubClient()
    )

    res = TestClient(app).delete(f"/admin/runs/{run.id}")

    assert res.status_code == 200
    assert calls == [str(run.id)]


def test_admin_delete_removes_the_row_even_when_delete_job_raises(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = add_project(db, admin_user(db), Visibility.PRIVATE)
    run = add_run(db, admin_user(db), git_sha="a" * 40, project_id=project.id)
    run_id = run.id

    class _RaisingClient:
        def delete(self, jid: str, workdir: str) -> None:
            msg = "backend unreachable"
            raise RuntimeError(msg)

    monkeypatch.setattr(
        app.state.backend_registry, "get_backend", lambda _backend_id: _RaisingClient()
    )

    res = TestClient(app).delete(f"/admin/runs/{run_id}")

    assert res.status_code == 200
    with new_session() as fresh:
        assert fresh.get(Run, run_id) is None


def test_admin_delete_unknown_run_is_404(app: FastAPI, db: Session) -> None:
    res = TestClient(app).delete(f"/admin/runs/{uuid.uuid4()}")

    assert res.status_code == 404


def test_admin_delete_by_plain_user_is_403(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_user(db))
    authenticate_as(app, add_user(db))

    res = TestClient(app).delete(f"/admin/runs/{run.id}")

    assert res.status_code == 403
