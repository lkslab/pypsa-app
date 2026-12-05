"""HTTP-seam tests for the admin run endpoints, listing everything and deleting past
project membership.

Runs are seeded terminal except in the callback test, the one that reaches
``delete_run``'s settle-CANCELLED branch (covered in depth in test_runs_control.py).
"""

import logging
import uuid

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    LedgerEntry,
    LedgerKind,
    Meter,
    Project,
    ProjectRole,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.access.audit import AUDIT_LOGGER
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((admin_router, "/admin"),)


def _add_hpc_backend(db: Session) -> ComputeBackendRow:
    b = ComputeBackendRow(
        name=f"hpc-{uuid.uuid4().hex[:6]}",
        type=BackendType.SLURM_SSH,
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


def test_admin_list_sorts_by_cost(app: FastAPI, db: Session) -> None:
    project = add_project(db, add_user(db), name="private")
    spent = add_run(db, project)
    free = add_run(db, project)
    db.add(
        LedgerEntry(
            user_id=add_user(db).id,
            project_id=project.id,
            kind=LedgerKind.USAGE,
            meter=Meter.COMPUTE,
            amount=-500,
            quantity=1,
            source_kind="run",
            source_id=str(spent.id),
        )
    )
    db.commit()

    client = TestClient(app)

    def ids(direction: str) -> list[str]:
        res = client.get(f"/admin/runs?sort_by=cost&sort_dir={direction}")
        assert res.status_code == 200
        return [r["id"] for r in res.json()["data"]]

    assert ids("desc") == [str(spent.id), str(free.id)]
    assert ids("asc") == [str(free.id), str(spent.id)]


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
    fake = install_fake_backend(FakeComputeBackend())

    res = TestClient(app).delete(f"/admin/runs/{run.id}")

    assert res.status_code == 200
    assert fake.deleted == [str(run.id)]


def test_admin_delete_removes_the_row_even_when_delete_job_raises(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = add_project(db, add_user(db))
    run = add_run(db, project, git_sha="a" * 40)
    run_id = run.id

    fake = install_fake_backend(FakeComputeBackend())

    async def _boom(jid: str, workdir: str) -> None:
        msg = "backend unreachable"
        raise RuntimeError(msg)

    monkeypatch.setattr(fake, "delete", _boom)

    res = TestClient(app).delete(f"/admin/runs/{run_id}")

    assert res.status_code == 200
    with new_session() as fresh:
        assert fresh.get(Run, run_id) is None


def test_admin_delete_of_an_active_run_fires_the_owners_callback_once(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.services.runs import callback as callback_module

    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        callback_module, "_post", lambda url, payload: calls.append((url, payload))
    )
    install_fake_backend(FakeComputeBackend())
    run = add_run(db, add_project(db, add_user(db)), RunStatus.RUNNING)
    run.callback_url = "https://example.invalid/hook"
    db.commit()
    run_id = run.id

    res = TestClient(app).delete(f"/admin/runs/{run_id}")

    assert res.status_code == 200
    assert calls == [
        (
            "https://example.invalid/hook",
            {"run_id": str(run_id), "status": "CANCELLED"},
        )
    ]


def test_admin_delete_unknown_run_is_404(app: FastAPI) -> None:
    res = TestClient(app).delete(f"/admin/runs/{uuid.uuid4()}")

    assert res.status_code == 404


def test_admin_delete_by_plain_user_is_403(app: FastAPI, db: Session) -> None:
    run = add_run(db, add_project(db, add_user(db)))
    authenticate_as(app, add_user(db))

    res = TestClient(app).delete(f"/admin/runs/{run.id}")

    assert res.status_code == 403


def _overrides(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.message == "admin.override"]


def test_admin_delete_emits_the_audit_event(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    admin = admin_user(db)
    project = add_project(db, add_user(db))
    run = add_run(db, project)

    with caplog.at_level("INFO", logger=AUDIT_LOGGER):
        res = TestClient(app).delete(f"/admin/runs/{run.id}")

    assert res.status_code == 200
    [record] = _overrides(caplog)
    assert record.actor_id == str(admin.id)  # type: ignore[attr-defined]
    assert record.project_id == str(project.id)  # type: ignore[attr-defined]
    assert record.action == f"DELETE /admin/runs/{run.id}"  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "role", [ProjectRole.EDITOR, ProjectRole.VIEWER], ids=["editor", "viewer"]
)
def test_admin_deleting_with_a_membership_row_is_not_audited(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture, role: ProjectRole
) -> None:
    """The membership row wins in ``effective_role``, so no override is logged."""
    admin = admin_user(db)
    project = add_project(db, add_user(db))
    add_member(db, project, admin, role)
    run = add_run(db, project)
    run_id = run.id

    with caplog.at_level("INFO", logger=AUDIT_LOGGER):
        res = TestClient(app).delete(f"/admin/runs/{run_id}")

    assert res.status_code == 200
    assert not _overrides(caplog)
    with new_session() as fresh:
        assert fresh.get(Run, run_id) is None
