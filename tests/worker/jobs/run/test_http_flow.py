"""Run creation through the routes with a worker draining the queued job.

The route inserts the QUEUED row and its job, and `drain_jobs` runs the job body
the way a worker would. Registered projects run their working tree as-is.
"""

import os
import shutil
import uuid
from pathlib import Path

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend import jobs
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Project,
    ProjectRole,
    Run,
    RunStatus,
    User,
)
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.backend.workdir.paths import project_dir
from runner.models import JobStatusResponse
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.git import git, mark_checkout
from tests.support.jobs import drain_jobs
from tests.support.users import (
    add_member,
    add_user,
    admin_user,
    authenticate_as,
)

JSON = {"Accept": "application/json"}


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((runs_router, "/runs"),)


def add_pinned_project(db: Session, owner: User, workflow_url: str) -> Project:
    """A provisioned project pinned to ``workflow_url``, with a marker clone on disk.

    Only ``has_workflow``'s presence check needs satisfying here, not a
    real git repository — the flow's own git operations on this empty ``.git``
    are exactly what makes the FAILED-fast tests below fail fast.
    """
    project = Project(name="p", workflow_url=workflow_url, workflow_sha="a" * 40)
    db.add(project)
    db.commit()
    mark_checkout(project_dir(project))
    return project


def add_local_backend(app: FastAPI, db: Session) -> ComputeBackendRow:
    b = ComputeBackendRow(name="local", type=BackendType.LOCAL, is_active=True)
    db.add(b)
    db.commit()
    return b


def add_allowlist_row(db: Session, backend: ComputeBackendRow, user: User) -> None:
    backend.allowlist_users.append(user)
    db.commit()


def test_local_run_creation_returns_queued_and_a_worker_settles_it(
    app: FastAPI, db: Session, tmp_path
) -> None:
    """The route inserts the QUEUED row and its job, and a worker executes it by id.

    The workflow's marker ``.git`` is not a real repository, so the run's ``git remote
    get-url`` fails fast and the row lands on FAILED, proving the job updated the row
    the route created.
    """
    owner = admin_user(db)
    project = add_pinned_project(db, owner, str(tmp_path / "no-such-origin"))
    add_local_backend(app, db)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["status"] == "QUEUED"
    assert body["effective_role"] == "owner"
    run_id = uuid.UUID(body["id"])

    assert drain_jobs(kinds=("run",)) == 1

    with new_session() as session:
        row = session.get(Run, run_id)
    assert row is not None
    assert row.status == RunStatus.FAILED


# --- HPC-backend creation: enqueues the run job -----------------------


def add_hpc_backend(app: FastAPI, db: Session, name: str = "hpc") -> ComputeBackendRow:
    """Inserts the row only, a fake resolver must already be installed."""
    b = ComputeBackendRow(name=name, type=BackendType.SLURM_SSH, is_active=True)
    db.add(b)
    db.commit()
    return b


def test_hpc_run_creation_returns_queued_and_a_worker_launches_it(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The route contacts no backend, so the row stays QUEUED with no ``git_sha`` until
    a worker executes the job and submits under the run's own id.
    """
    owner = admin_user(db)
    workflow = "https://example.invalid/wf.git"
    project = add_pinned_project(db, owner, workflow)
    fake = FakeComputeBackend(
        statuses=[
            JobStatusResponse(job_id="", state="exited", exit_code=0, git_sha="a" * 40)
        ],
        health_response=None,
    )
    install_fake_backend(fake)
    backend = add_hpc_backend(app, db)

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={
            "project_id": str(project.id),
            "workflow": workflow,
            "backend_id": str(backend.id),
        },
    )

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["status"] == "QUEUED"
    run_id = uuid.UUID(body["id"])
    assert fake.created == []
    with new_session() as session:
        row = session.get(Run, run_id)
        assert row is not None
        assert row.status == RunStatus.QUEUED
        assert row.git_sha is None
        job = jobs.open_job(session, "run", run_id)
        assert job is not None
        assert job.group_key == f"project:{project.id}"

    assert drain_jobs(kinds=("run",)) == 1

    # The backend is keyed by whatever job id the caller picks, so the run body
    # submits under the run's own id.
    assert [job_id for job_id, _spec in fake.created] == [str(run_id)]
    with new_session() as session:
        row = session.get(Run, run_id)
        assert row is not None
        assert row.git_sha == "a" * 40


# --- registered projects run the working tree as-is ----------------------


def registered_project(db: Session, owner: User, path: Path) -> Project:
    """A project whose workdir is the user's own checkout at ``path``."""
    path.mkdir(parents=True, exist_ok=True)
    git("init", "-q", "-b", "main", cwd=path)
    (path / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    git("add", ".", cwd=path)
    git("commit", "-q", "-m", "init", cwd=path)
    project = Project(name=path.name, path=str(path), workflow_sha="pinned")
    db.add(project)
    db.commit()
    return project


def remote_backend(app: FastAPI, db: Session) -> ComputeBackendRow:
    """Inserts the row only, a caller must already have installed a fake resolver."""
    b = ComputeBackendRow(name="cluster", type=BackendType.SLURM_SSH)
    db.add(b)
    db.commit()
    return b


def _settled_run(run_id: uuid.UUID) -> Run:
    """Execute the queued run job, then read the settled row."""
    drain_jobs(kinds=("run",))
    with new_session() as session:
        row = session.get(Run, run_id)
        assert row is not None
        assert row.status in TERMINAL_STATUSES, f"run {run_id} never settled"
        session.expunge(row)
        return row


def test_registered_project_runs_its_directory_in_place(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The flow records the user's HEAD and dirtiness, touches nothing, and
    leaves the registration pin alone. The fake pixi installs the env but
    fails every run, so it ends FAILED after preparation, which is exactly the
    point where in-place state is written."""
    add_local_backend(app, db)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    shim = bindir / "pixi"
    shim.write_text('#!/bin/bash\n[ "$1" = "install" ] && exit 0\nexit 1\n')
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    repo = tmp_path / "study"
    project = registered_project(db, admin_user(db), repo)
    (repo / "pixi.lock").write_text("version: 6\n")
    git("add", "pixi.lock", cwd=repo)
    git("commit", "-q", "-m", "lock", cwd=repo)
    head = git("rev-parse", "HEAD", cwd=repo)
    (repo / "Snakefile").write_text("rule all:\n    shell: 'echo edited'\n")

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 201, res.text
    # The run records the tree it ran, not a git URL it never had.
    assert res.json()["workflow"] == str(repo)
    row = _settled_run(uuid.UUID(res.json()["id"]))
    assert row.git_sha == head
    assert row.git_dirty is True
    assert "edited" in (repo / "Snakefile").read_text()
    db.expire_all()
    assert db.get(Project, project.id).workflow_sha == "pinned"


def test_registered_project_ignores_a_workflow_and_git_ref_in_the_body(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """``workflow`` and ``git_ref`` no longer exist on ``RunCreate``, so a body
    still carrying them (an older client) changes nothing: pydantic drops the
    unknown fields and the run executes the checkout in place regardless."""
    add_local_backend(app, db)
    project = registered_project(db, admin_user(db), tmp_path / "study")

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={
            "project_id": str(project.id),
            "workflow": "https://github.com/PyPSA/pypsa-eur",
            "git_ref": "main",
        },
    )

    assert res.status_code == 201, res.text
    assert res.json()["workflow"] == str(tmp_path / "study")
    db.refresh(project)
    assert project.workflow_url is None


def test_registered_project_runs_on_a_remote_backend(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The checkout is pushed to the cluster and results pulled back into it."""
    install_fake_backend(FakeComputeBackend())
    backend = remote_backend(app, db)
    repo = tmp_path / "study"
    project = registered_project(db, admin_user(db), repo)

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(backend.id)},
    )

    assert res.status_code == 201, res.text
    assert res.json()["workflow"] == str(repo)
    row = db.get(Run, uuid.UUID(res.json()["id"]))
    assert row is not None
    assert row.backend_id == backend.id


def test_registered_project_still_honours_the_backend_allowlist(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(FakeComputeBackend())
    add_local_backend(app, db)
    backend = remote_backend(app, db)
    project = registered_project(db, admin_user(db), tmp_path / "study")
    member = add_user(db)
    add_member(db, project, member, ProjectRole.EDITOR)
    add_allowlist_row(db, backend, add_user(db))
    authenticate_as(app, member)

    res = TestClient(app).post(
        "/runs/",
        headers=JSON,
        json={"project_id": str(project.id), "backend_id": str(backend.id)},
    )

    assert res.status_code == 403
    assert res.json()["detail"] == "You don't have access to the requested backend"


def test_registered_project_with_a_vanished_directory_is_409(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    add_local_backend(app, db)
    repo = tmp_path / "study"
    project = registered_project(db, admin_user(db), repo)
    # Any reason the directory is gone yields the same 409.
    shutil.rmtree(repo)

    res = TestClient(app).post(
        "/runs/", headers=JSON, json={"project_id": str(project.id)}
    )

    assert res.status_code == 409
    assert "unavailable" in res.json()["detail"]
