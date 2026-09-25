"""HTTP-seam tests for the admin run endpoints, GET (list everything) and
DELETE (bypasses project membership, ``control.delete_run``).

Runs are seeded terminal throughout, so ``delete_run``'s Prefect-cancel
branch (already covered under the ``prefect`` marker in test_run_routes.py)
never fires here and this module needs no Prefect harness.
"""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    BackendType,
    Project,
    ProjectRole,
    Run,
    RunStatus,
    SnakedispatchBackend,
)
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((admin_router, "/admin"))


def _add_hpc_backend(db: Session) -> SnakedispatchBackend:
    b = SnakedispatchBackend(
        name=f"hpc-{uuid.uuid4().hex[:6]}",
        type=BackendType.LAUNCHER,
        url="http://hpc.invalid",
        is_active=True,
    )
    db.add(b)
    db.commit()
    return b


def add_run(
    db: Session,
    project: Project,
    status: RunStatus = RunStatus.COMPLETED,
    git_sha: str | None = None,
) -> Run:
    run = Run(
        id=uuid.uuid4(),
        backend_id=_add_hpc_backend(db).id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=status,
        git_sha=git_sha,
    )
    db.add(run)
    db.commit()
    return run


# --- GET /admin/runs ---------------------------------------------------------


def test_admin_lists_everything_regardless_of_membership(
    app: FastAPI, db: Session
) -> None:
    add_run(db, add_project(db, add_user(db), name="private"))

    res = TestClient(app).get("/admin/runs")

    assert res.status_code == 200
    assert res.json()["meta"]["total"] == 1


def test_admin_list_by_plain_user_is_403(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/admin/runs")

    assert res.status_code == 403


# --- PATCH /admin/runs/{id} is gone -----------------------------------------


def test_admin_patch_route_is_gone(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_project(db, add_user(db)))

    res = TestClient(app).patch(f"/admin/runs/{run.id}", json={"user_id": None})

    assert res.status_code in (404, 405)


# --- DELETE /admin/runs/{id} -------------------------------------------------


def test_admin_delete_removes_a_terminal_local_run(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_project(db, admin_user(db)))
    run_id = run.id

    res = TestClient(app).delete(f"/admin/runs/{run_id}")

    assert res.status_code == 200
    assert res.json()["message"] == "Run removed"
    with new_session() as fresh:
        assert fresh.get(Run, run_id) is None


def test_admin_delete_of_an_hpc_run_calls_delete_job_once(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = add_project(db, add_user(db))
    run = add_run(db, project, git_sha="a" * 40)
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
    project = add_project(db, add_user(db))
    run = add_run(db, project, git_sha="a" * 40)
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


def test_admin_delete_unknown_run_is_404(app: FastAPI) -> None:
    res = TestClient(app).delete(f"/admin/runs/{uuid.uuid4()}")

    assert res.status_code == 404


def test_admin_delete_by_plain_user_is_403(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_project(db, add_user(db)))
    authenticate_as(app, add_user(db))

    res = TestClient(app).delete(f"/admin/runs/{run.id}")

    assert res.status_code == 403


def test_admin_delete_emits_the_audit_event(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    admin = admin_user(db)
    project = add_project(db, add_user(db))
    run = add_run(db, project)

    with caplog.at_level("INFO", logger="pypsa_app.backend.audit"):
        res = TestClient(app).delete(f"/admin/runs/{run.id}")

    assert res.status_code == 200
    [record] = [r for r in caplog.records if r.message == "admin.override"]
    assert record.actor_id == str(admin.id)
    assert record.project_id == str(project.id)
    assert record.action == "delete run"


def test_admin_deleting_a_run_in_a_project_it_is_a_member_of_is_not_audited(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    admin = admin_user(db)
    project = add_project(db, add_user(db))
    add_member(db, project, admin, ProjectRole.EDITOR)
    run = add_run(db, project)

    with caplog.at_level("INFO", logger="pypsa_app.backend.audit"):
        res = TestClient(app).delete(f"/admin/runs/{run.id}")

    assert res.status_code == 200
    assert not [r for r in caplog.records if r.message == "admin.override"]


def test_admin_holding_only_a_viewer_row_still_deletes_and_is_audited(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    """A VIEWER membership row resolves ``via_admin=False``, but PROJECTS_MANAGE_ALL
    is still what makes this delete possible, so it must be audited too."""
    admin = admin_user(db)
    project = add_project(db, add_user(db))
    add_member(db, project, admin, ProjectRole.VIEWER)
    run = add_run(db, project)

    with caplog.at_level("INFO", logger="pypsa_app.backend.audit"):
        res = TestClient(app).delete(f"/admin/runs/{run.id}")

    assert res.status_code == 200
    [record] = [r for r in caplog.records if r.message == "admin.override"]
    assert record.actor_id == str(admin.id)
    assert record.project_id == str(project.id)
    assert record.action == "delete run"
