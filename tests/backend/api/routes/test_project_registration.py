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

from pypsa_app.backend.api.routes.project_networks import (
    router as project_networks_router,
)
from pypsa_app.backend.api.routes.projects import local_router
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.models import Project, User
from pypsa_app.backend.services.projects.local import register_project_dir
from tests.support.git import git
from tests.support.jobs import drain_jobs
from tests.support.waiting import wait_for

if TYPE_CHECKING:
    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    # Local router first, matching main._include_routers, so /browse isn't
    # swallowed by GET /{project_id}.
    return (
        (local_router, "/projects"),
        (projects_router, "/projects"),
        (project_networks_router, "/projects"),
    )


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


def networks_of(client: TestClient, project_id: str) -> dict[str, dict]:
    res = client.get(f"/projects/{project_id}/networks")
    assert res.status_code == 200, res.text
    return {entry["path"]: entry for entry in res.json()["data"]}


def test_register_surfaces_the_directorys_networks(
    app: FastAPI, tmp_path: Path, nc_file: Path
) -> None:
    repo = make_repo(tmp_path / "my-study")
    (repo / "results").mkdir()
    shutil.copy(nc_file, repo / "results" / "net.nc")
    client = TestClient(app)

    res = client.post("/projects/register", json={"path": str(repo)})

    assert res.status_code == 201, res.text
    project_id = res.json()["id"]

    def converted() -> dict | None:
        drain_jobs(kinds=("reconcile",))
        entry = networks_of(client, project_id).get("results/net.record")
        return entry if entry and entry["state"] == "ready" else None

    entry = wait_for(
        converted, timeout=60, interval=0.3, message="network never converted"
    )
    assert entry["origin"] == "converted"
    assert (repo / "results" / "net.nc").read_bytes() == nc_file.read_bytes()
    # The record stays out of the user's git status.
    assert ".record" not in git("status", "--porcelain", cwd=repo)


def test_unregistering_leaves_the_records_on_disk(
    app: FastAPI, tmp_path: Path, nc_file: Path
) -> None:
    repo = make_repo(tmp_path / "my-study")
    shutil.copy(nc_file, repo / "net.nc")
    client = TestClient(app)
    project_id = client.post("/projects/register", json={"path": str(repo)}).json()[
        "id"
    ]

    def _converted() -> bool | None:
        drain_jobs(kinds=("reconcile",))
        entry = networks_of(client, project_id).get("net.record", {})
        return (entry.get("state") == "ready") or None

    wait_for(
        _converted,
        timeout=60,
        interval=0.3,
        message="network never converted",
    )

    res = client.delete(f"/projects/{project_id}")

    assert res.status_code == 200, res.text
    assert (repo / "net.record").is_dir()
    assert (repo / "net.nc").exists()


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


def test_register_keeps_the_directory_name_with_the_default_flag_false(
    app: FastAPI, tmp_path: Path
) -> None:
    repo = make_repo(tmp_path / "my-study")
    client = TestClient(app)

    res = client.post("/projects/register", json={"path": str(repo)})

    assert res.status_code == 201, res.text
    assert res.json()["name"] == "my-study"
    assert res.json()["name_is_default"] is False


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


def test_recloning_into_a_known_path_reattaches_the_same_project(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    """Deleted and cloned again: the row survives, its stamp does not."""
    repo = make_repo(tmp_path / "study")
    client = TestClient(app)
    first = client.post("/projects/register", json={"path": str(repo)}).json()
    shutil.rmtree(repo)
    make_repo(tmp_path / "study", origin="https://example.com/again.git")

    res = client.post("/projects/register", json={"path": str(repo)})

    assert res.status_code == 201, res.text
    assert res.json()["id"] == first["id"]
    assert identity_of(repo) == {"project_id": first["id"]}
    assert len(db.scalars(select(Project)).all()) == 1
    project = db.get(Project, uuid.UUID(first["id"]))
    assert project.workflow_sha == head_of(repo)
    assert project.workflow_url == "https://example.com/again.git"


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
    assert not (repo / ".pypsa-app").exists()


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


def test_register_with_a_stray_workflow_key_still_adopts_synchronously(
    app: FastAPI, tmp_path: Path
) -> None:
    """Registration is synchronous only. A `workflow` key in the body is a
    leftover from an older client and is ignored, never queuing a clone
    (there is nothing to clone, the directory must already be a checkout)."""
    target = make_repo(tmp_path / "already-a-checkout")
    client = TestClient(app)

    res = client.post(
        "/projects/register",
        json={
            "path": str(target),
            "workflow": "https://example.invalid/study.git",
            "ref": "main",
        },
    )

    assert res.status_code == 201, res.text
    assert res.json()["path"] == str(target)
    assert res.json()["workflow_url"] is None


# --- the service, directly ------------------------------------------------


def test_register_project_dir_returns_the_row_for_a_repo_without_a_remote(
    app: FastAPI, tmp_path: Path, db: Session
) -> None:
    repo = make_repo(tmp_path / "study")

    project = register_project_dir(db, repo, system_user(db))

    assert project.workflow_url is None
    assert project.workflow_sha == head_of(repo)


def test_first_registration_stamps_the_identity_through_create_project(
    app: FastAPI, tmp_path: Path, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.services.projects import project as project_service

    stamped: list[uuid.UUID] = []
    real = project_service.write_project_identity

    def spy(project: Project) -> None:
        stamped.append(project.id)
        real(project)

    monkeypatch.setattr(project_service, "write_project_identity", spy)
    repo = make_repo(tmp_path / "study")

    project = register_project_dir(db, repo, system_user(db))

    assert stamped == [project.id]
    assert identity_of(repo) == {"project_id": str(project.id)}
