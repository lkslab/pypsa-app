"""Registering a user-owned checkout as a project, and browsing for one.

The local-mode entry point, the app adopts an existing workflow checkout
without copying, cloning, or checking anything out.
"""

from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from pypsa_app.backend.api.routes.projects import local_router
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import RegistrationError
from pypsa_app.backend.models import AgentSession, Project, User
from pypsa_app.backend.services import workdir_git
from pypsa_app.backend.services.project_registry import (
    clone_and_register,
    register_project_dir,
)
from tests.helpers.git import git
from tests.helpers.waiting import wait_for

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.prefect


@pytest.fixture
def app(app_factory) -> FastAPI:
    # Local router first, matching main._include_routers, so /browse isn't
    # swallowed by GET /{project_id}.
    return app_factory((local_router, "/projects"), (projects_router, "/projects"))


def make_repo(path: Path, origin: str | None = None) -> Path:
    """A checkout with one commit, optionally carrying an origin remote."""
    path.mkdir(parents=True, exist_ok=True)
    git("init", "-q", "-b", "main", cwd=path)
    (path / "Snakefile").write_text("rule all:\n    shell: 'echo hi'\n")
    git("add", ".", cwd=path)
    git("commit", "-q", "-m", "init", cwd=path)
    if origin is not None:
        git("remote", "add", "origin", origin, cwd=path)
    return path


def head_of(path: Path) -> str:
    return git("rev-parse", "HEAD", cwd=path)


def identity_of(path: Path) -> dict:
    return json.loads((path / ".pypsa-app" / "project.json").read_text())


def system_user(db: Session) -> User:
    return db.scalar(select(User).where(User.username == "system"))


# --- registering a directory ---------------------------------------------


def test_register_adopts_the_directory_as_a_project(
    app: FastAPI, tmp_path: Path
) -> None:
    repo = make_repo(tmp_path / "my-study", origin="git@github.com:me/study.git")
    client = TestClient(app)

    res = client.post("/projects/register", json={"path": str(repo)})

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["name"] == "my-study"
    assert body["path"] == str(repo)
    assert body["path_missing"] is False
    assert body["workflow_sha"] == head_of(repo)
    # Informational only, so a non-http remote is kept rather than refused.
    assert body["workflow_url"] == "git@github.com:me/study.git"


def test_register_stamps_the_identity_file_and_the_git_exclude(
    app: FastAPI, tmp_path: Path
) -> None:
    repo = make_repo(tmp_path / "study")
    client = TestClient(app)

    res = client.post("/projects/register", json={"path": str(repo)})

    project_id = res.json()["id"]
    assert identity_of(repo) == {"project_id": project_id}
    exclude = (repo / ".git" / "info" / "exclude").read_text()
    assert ".pypsa-app/" in exclude.splitlines()


def test_register_is_idempotent_on_the_git_exclude(
    app: FastAPI, tmp_path: Path
) -> None:
    repo = make_repo(tmp_path / "study")
    client = TestClient(app)

    client.post("/projects/register", json={"path": str(repo)})
    client.post("/projects/register", json={"path": str(repo)})

    exclude = (repo / ".git" / "info" / "exclude").read_text()
    assert exclude.splitlines().count(".pypsa-app/") == 1


def test_reregistering_a_moved_directory_reattaches_the_same_project(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    repo = make_repo(tmp_path / "study")
    client = TestClient(app)
    first = client.post("/projects/register", json={"path": str(repo)}).json()

    moved = tmp_path / "moved" / "study"
    moved.parent.mkdir()
    shutil.move(str(repo), str(moved))
    res = client.post("/projects/register", json={"path": str(moved)})

    assert res.status_code == 201, res.text
    assert res.json()["id"] == first["id"]
    assert res.json()["path"] == str(moved)
    assert len(db.scalars(select(Project)).all()) == 1


def test_recloning_into_a_known_path_starts_a_fresh_project(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    """Nothing survives a re-clone, the stale project and its contents go."""
    repo = make_repo(tmp_path / "study")
    client = TestClient(app)
    first = client.post("/projects/register", json={"path": str(repo)}).json()
    session = AgentSession(
        user_id=system_user(db).id, project_id=uuid.UUID(first["id"])
    )
    db.add(session)
    db.commit()
    session_id = session.id
    db.expunge(session)
    shutil.rmtree(repo)
    make_repo(tmp_path / "study", origin="https://example.com/again.git")

    res = client.post("/projects/register", json={"path": str(repo)})

    assert res.status_code == 201, res.text
    assert res.json()["id"] != first["id"]
    assert identity_of(repo) == {"project_id": res.json()["id"]}
    assert [str(p.id) for p in db.scalars(select(Project)).all()] == [res.json()["id"]]
    assert db.get(AgentSession, session_id) is None
    assert repo.is_dir()
    assert head_of(repo) == res.json()["workflow_sha"]


def test_stale_identity_file_starts_a_fresh_project(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    repo = make_repo(tmp_path / "study")
    client = TestClient(app)
    first = client.post("/projects/register", json={"path": str(repo)}).json()
    # The row is gone but the directory still claims it, e.g. a wiped database.
    db.delete(db.get(Project, uuid.UUID(first["id"])))
    db.commit()

    res = client.post("/projects/register", json={"path": str(repo)})

    assert res.status_code == 201, res.text
    assert res.json()["id"] != first["id"]
    assert identity_of(repo) == {"project_id": res.json()["id"]}


def test_a_broken_identity_file_is_refused_not_forgotten(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    """A corrupt stamp must not look like a re-clone and delete the project."""
    repo = make_repo(tmp_path / "study")
    client = TestClient(app)
    first = client.post("/projects/register", json={"path": str(repo)}).json()
    (repo / ".pypsa-app" / "project.json").write_text("not json")

    res = client.post("/projects/register", json={"path": str(repo)})

    assert res.status_code == 422, res.text
    assert "project.json" in res.json()["detail"]
    assert db.get(Project, uuid.UUID(first["id"])) is not None


def test_registering_a_non_git_directory_is_refused(
    app: FastAPI, tmp_path: Path
) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()

    res = TestClient(app).post("/projects/register", json={"path": str(plain)})

    assert res.status_code == 422
    assert "not a git repository" in res.json()["detail"]


def test_registering_a_missing_directory_is_a_404(app: FastAPI, tmp_path: Path) -> None:
    res = TestClient(app).post(
        "/projects/register", json={"path": str(tmp_path / "no")}
    )

    assert res.status_code == 404


def test_registering_a_file_is_a_404(app: FastAPI, tmp_path: Path) -> None:
    file = tmp_path / "network.nc"
    file.write_text("x")

    res = TestClient(app).post("/projects/register", json={"path": str(file)})

    assert res.status_code == 404


def test_registering_a_relative_path_is_refused(app: FastAPI) -> None:
    res = TestClient(app).post("/projects/register", json={"path": "study"})

    assert res.status_code == 422
    assert "absolute" in res.json()["detail"]


def test_path_missing_flips_once_the_directory_is_gone(
    app: FastAPI, tmp_path: Path
) -> None:
    repo = make_repo(tmp_path / "study")
    client = TestClient(app)
    project_id = client.post("/projects/register", json={"path": str(repo)}).json()[
        "id"
    ]

    shutil.move(str(repo), str(tmp_path / "elsewhere"))

    body = client.get(f"/projects/{project_id}").json()
    assert body["path"] == str(repo)
    assert body["path_missing"] is True


def test_deleting_a_registered_project_leaves_the_directory_alone(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    repo = make_repo(tmp_path / "study")
    client = TestClient(app)
    project_id = client.post("/projects/register", json={"path": str(repo)}).json()[
        "id"
    ]

    res = client.delete(f"/projects/{project_id}")

    assert res.status_code == 200, res.text
    assert res.json()["message"] == "Project unregistered"
    assert db.get(Project, uuid.UUID(project_id)) is None
    assert (repo / "Snakefile").is_file()
    assert identity_of(repo) == {"project_id": project_id}


def test_deleting_a_provisioned_project_still_reports_a_delete(app: FastAPI) -> None:
    client = TestClient(app)
    project_id = client.post("/projects/", json={"name": "p"}).json()["id"]

    res = client.delete(f"/projects/{project_id}")

    assert res.json()["message"] == "Project deleted"


# --- browsing the filesystem ---------------------------------------------


def test_browse_lists_directories_and_flags_the_git_ones(
    app: FastAPI, tmp_path: Path
) -> None:
    root = tmp_path / "home"
    make_repo(root / "study")
    (root / "notes").mkdir(parents=True)
    (root / ".hidden").mkdir()
    (root / "readme.txt").write_text("x")

    body = TestClient(app).get("/projects/browse", params={"path": str(root)}).json()

    assert body["path"] == str(root)
    assert body["parent"] == str(tmp_path)
    by_name = {entry["name"]: entry for entry in body["entries"]}
    assert set(by_name) == {"study", "notes"}
    assert by_name["study"]["is_git_repo"] is True
    assert by_name["study"]["path"] == str(root / "study")
    assert by_name["notes"]["is_git_repo"] is False
    assert by_name["notes"]["kind"] == "dir"


def test_browse_lists_network_files_without_asking(
    app: FastAPI, tmp_path: Path
) -> None:
    root = tmp_path / "home"
    root.mkdir()
    (root / "sub").mkdir()
    (root / "net.nc").write_text("x")
    (root / "net.h5").write_text("x")
    (root / "net.xlsx").write_text("x")
    (root / "other.csv").write_text("x")
    client = TestClient(app)

    body = client.get("/projects/browse", params={"path": str(root)}).json()

    entries = {e["name"]: e for e in body["entries"]}
    assert set(entries) == {"sub", "net.nc", "net.h5", "net.xlsx"}
    assert entries["net.nc"]["kind"] == "file"
    assert entries["net.nc"]["is_git_repo"] is False


def test_browse_defaults_to_the_working_directory(
    app: FastAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "cwd"
    (root / "sub").mkdir(parents=True)
    monkeypatch.setattr(Path, "cwd", lambda: root)
    client = TestClient(app)

    body = client.get("/projects/browse").json()

    assert body["path"] == str(root)
    assert [e["name"] for e in body["entries"]] == ["sub"]


def test_browse_of_a_missing_path_is_a_404(app: FastAPI, tmp_path: Path) -> None:
    res = TestClient(app).get("/projects/browse", params={"path": str(tmp_path / "no")})

    assert res.status_code == 404


# --- clone and register --------------------------------------------------


def test_clone_and_register_refuses_a_non_http_workflow(tmp_path: Path) -> None:
    with pytest.raises(RegistrationError) as excinfo:
        clone_and_register(
            path=str(tmp_path / "target"),
            workflow_url="git@github.com:me/study.git",
            ref=None,
            user_id=str(uuid.uuid4()),
        )

    assert excinfo.value.status_code == 422
    assert "http" in str(excinfo.value)


def test_clone_and_register_refuses_a_non_empty_target(
    app: FastAPI, tmp_path: Path
) -> None:
    target = tmp_path / "target"
    target.mkdir()
    (target / "leftover.txt").write_text("x")

    with pytest.raises(RegistrationError) as excinfo:
        clone_and_register(
            path=str(target),
            workflow_url="https://example.invalid/study.git",
            ref=None,
            user_id=str(uuid.uuid4()),
        )

    assert excinfo.value.status_code == 422


def test_clone_and_register_registers_the_fresh_clone(
    app: FastAPI, tmp_path: Path, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "target"
    monkeypatch.setattr(
        workdir_git,
        "clone_repo",
        lambda url, dest, ref=None: make_repo(dest, origin=url),
    )
    user_id = str(system_user(db).id)

    project_id = clone_and_register(
        path=str(target),
        workflow_url="https://example.invalid/study.git",
        ref="main",
        user_id=user_id,
    )

    project = db.get(Project, uuid.UUID(project_id))
    assert project is not None
    assert project.path == str(target)
    assert project.workflow_sha == head_of(target)
    assert identity_of(target) == {"project_id": project_id}


def test_register_with_a_workflow_queues_the_clone(
    app: FastAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "cloned"
    monkeypatch.setattr(
        workdir_git,
        "clone_repo",
        lambda url, dest, ref=None: make_repo(dest, origin=url),
    )
    client = TestClient(app)

    res = client.post(
        "/projects/register",
        json={
            "path": str(target),
            "workflow": "https://example.invalid/study.git",
            "ref": "main",
        },
    )

    assert res.status_code == 202, res.text
    assert res.json()["task_id"]
    project = _wait_for_project(str(target))
    assert project["workflow_url"] == "https://example.invalid/study.git"


def _wait_for_project(path: str, timeout: float = 20.0) -> dict:
    """Poll for the row the background clone flow registers."""

    def _check() -> dict | None:
        with new_session() as db:
            project = db.scalar(select(Project).where(Project.path == path))
            if project is not None:
                return {
                    "id": str(project.id),
                    "workflow_url": project.workflow_url,
                    "workflow_sha": project.workflow_sha,
                }
        return None

    return wait_for(
        _check,
        timeout=timeout,
        interval=0.05,
        message=f"no project was registered at {path}",
    )


# --- the service, directly ------------------------------------------------


def test_register_project_dir_returns_the_row_for_a_repo_without_a_remote(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    repo = make_repo(tmp_path / "study")

    project = register_project_dir(db, repo, system_user(db))

    assert project.workflow_url is None
    assert project.workflow_sha == head_of(repo)
