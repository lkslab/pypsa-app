"""Project routes: the working directory, upload and workflow clone."""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.streaming import file_download_response
from pypsa_app.backend.errors import ErrorCode, NotFoundError, UnprocessableError
from pypsa_app.backend.models import (
    Job,
    Project,
    UserStatus,
)
from pypsa_app.backend.workdir import git as workdir_git
from pypsa_app.backend.workdir.paths import (
    project_dir,
)
from tests.support.git import git, mark_checkout
from tests.support.jobs import drain_jobs, run_clone
from tests.support.settings import settings_override
from tests.support.users import (
    add_project,
    add_user,
    admin_user,
    anonymous,
    authenticate_as,
)


def test_contents_of_a_strangers_private_project_is_404(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, add_user(db))
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(f"/projects/{project.id}/contents")

    assert res.status_code == 404


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (UserStatus.PENDING, ErrorCode.ACCOUNT_PENDING),
        (UserStatus.DISABLED, ErrorCode.ACCOUNT_DISABLED),
    ],
)
def test_a_non_active_user_gets_403_with_the_account_code(
    app: FastAPI, db: Session, status: UserStatus, code: ErrorCode
) -> None:
    authenticate_as(app, add_user(db, status=status))

    res = TestClient(app).get("/projects/")

    assert res.status_code == 403
    assert res.json()["code"] == code


def test_read_only_user_can_browse_public_project_workdir(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, add_user(db), instance_visible=True)
    dest = project_dir(project) / "results" / "out.csv"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"data")
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(
        f"/projects/{project.id}/workdir", params={"path": "results"}
    )

    assert res.status_code == 200
    body = res.json()
    assert body["path"] == "results"
    assert "results/out.csv" in [e["path"] for e in body["entries"]]


def _project_with_image(db: Session) -> Project:
    project = add_project(db, add_user(db))
    dest = project_dir(project) / "figures" / "plot.png"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"\x89PNG")
    return project


def test_a_workdir_image_is_401_when_anonymous(app: FastAPI, db: Session) -> None:
    project = _project_with_image(db)
    anonymous(app)

    res = TestClient(app).get(f"/projects/{project.id}/workdir/figures/plot.png")

    assert res.status_code == 401


def test_a_workdir_image_of_a_strangers_project_is_404(
    app: FastAPI, db: Session
) -> None:
    project = _project_with_image(db)
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(f"/projects/{project.id}/workdir/figures/plot.png")

    assert res.status_code == 404


def test_read_only_user_cannot_upload_to_public_project(
    app: FastAPI, db: Session
) -> None:
    """A viewer role from instance_visible cannot upload, which needs EDITOR."""
    project = add_project(db, add_user(db), instance_visible=True)
    authenticate_as(app, add_user(db))

    res = TestClient(app).post(
        f"/projects/{project.id}/workdir/files",
        data={"path": "a.txt"},
        files={"file": ("a.txt", b"x", "text/plain")},
    )

    assert res.status_code == 403


def test_upload_over_the_limit_is_a_413(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    project.workflow_sha = "a" * 40
    db.commit()
    mark_checkout(project_dir(project))
    settings_override(mode="server", max_upload_size_mb=1)

    res = TestClient(app).post(
        f"/projects/{project.id}/workdir/files",
        data={"path": "big.bin"},
        files={
            "file": (
                "big.bin",
                b"x" * (2 * 1024 * 1024),
                "application/octet-stream",
            )
        },
    )

    assert res.status_code == 413, res.text
    assert not (project_dir(project) / "big.bin").exists()


def _clone_jobs(db: Session, project: Project) -> list[Job]:
    db.expire_all()
    return list(
        db.scalars(select(Job).where(Job.kind == "clone", Job.ref_id == project.id))
    )


def test_clone_workflow_with_explicit_workflow_and_no_ref_queues_ref_none(
    app: FastAPI, db: Session
) -> None:
    """A raw URL with no ref queues no ref."""
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    res = TestClient(app).post(
        f"/projects/{project.id}/workflow",
        json={"workflow": "https://example.com/study.git"},
    )

    assert res.status_code == 202, res.text
    [job] = _clone_jobs(db, project)
    assert job.group_key == f"project:{project.id}"
    db.refresh(project)
    assert project.workflow_url == "https://example.com/study.git"
    assert project.workflow_ref is None


def test_clone_workflow_on_a_registered_project_is_409(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """A registered project runs its own checkout in place; the app must
    never clone into a directory that belongs to the user."""
    owner = add_user(db)
    project = add_project(db, owner)
    project.path = str(tmp_path / "checkout")
    db.commit()
    authenticate_as(app, owner)

    res = TestClient(app).post(
        f"/projects/{project.id}/workflow",
        json={"workflow": "https://example.com/study.git"},
    )

    assert res.status_code == 409, res.text
    assert "own checkout" in res.json()["detail"]


def test_clone_workflow_second_post_once_ready_is_409(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    def fake_clone_repo(_url: str, dest: Path, _ref: str | None = None) -> None:
        _init_git_repo(dest)

    monkeypatch.setattr(workdir_git, "clone_repo", fake_clone_repo)
    project_id = project.id

    run_clone(project_id, "https://example.com/study.git", None)
    client = TestClient(app)

    res = client.post(
        f"/projects/{project.id}/workflow",
        json={"workflow": "https://github.com/other/repo"},
    )

    assert res.status_code == 409, res.text
    assert res.json()["code"] == ErrorCode.WORKFLOW_READY


def test_clone_workflow_post_while_cloning_is_a_conflict(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)
    client = TestClient(app)

    first = client.post(
        f"/projects/{project.id}/workflow",
        json={"workflow": "https://example.com/study.git"},
    )
    assert first.status_code == 202, first.text

    second = client.post(
        f"/projects/{project.id}/workflow",
        json={"workflow": "https://example.com/study.git"},
    )

    assert second.status_code == 409, second.text
    assert second.json()["code"] == ErrorCode.WORKFLOW_NOT_READY


def _init_git_repo(dest: Path) -> None:
    """A real, throwaway git repo at ``dest``, standing in for a landed clone."""
    dest.mkdir(parents=True, exist_ok=True)
    git("init", "-b", "main", cwd=dest)
    git("commit", "--allow-empty", "-m", "i", cwd=dest)
    (dest / ".git" / "info" / "exclude").write_text(".pypsa-app/\n")


def test_clone_workflow_failure_reports_failed_keeping_the_requested_url(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    def boom(_url: str, _dest: Path, _ref: str | None = None) -> None:
        msg = "repository not found"
        raise UnprocessableError(msg)

    monkeypatch.setattr(workdir_git, "clone_repo", boom)
    client = TestClient(app)

    res = client.post(
        f"/projects/{project.id}/workflow",
        json={"workflow": "https://example.invalid/study.git"},
    )
    assert res.status_code == 202, res.text

    drain_jobs()

    body = client.get(f"/projects/{project.id}/workflow").json()
    assert body["status"] == "failed"
    assert body["error"] == "repository not found"

    db.refresh(project)
    assert project.workflow_url == "https://example.invalid/study.git"
    assert project.workflow_sha is None
    assert project.workflow_error == "repository not found"


def test_clone_workflow_retry_after_a_failure_lands_ready(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    calls = {"n": 0}

    def flaky_clone(_url: str, dest: Path, _ref: str | None = None) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            msg = "repository not found"
            raise UnprocessableError(msg)
        _init_git_repo(dest)

    monkeypatch.setattr(workdir_git, "clone_repo", flaky_clone)
    client = TestClient(app)

    first = client.post(
        f"/projects/{project.id}/workflow",
        json={"workflow": "https://example.invalid/study.git"},
    )
    assert first.status_code == 202, first.text
    drain_jobs()
    failed = client.get(f"/projects/{project.id}/workflow")
    assert failed.json()["status"] == "failed"

    retry = client.post(
        f"/projects/{project.id}/workflow",
        json={"workflow": "https://example.invalid/study.git"},
    )
    assert retry.status_code == 202, retry.text
    drain_jobs()

    final = client.get(f"/projects/{project.id}/workflow")
    assert final.json()["status"] == "ready"
    assert final.json()["error"] is None


def test_browse_of_a_non_absolute_path_is_a_422(app: FastAPI) -> None:
    res = TestClient(app).get("/projects/browse", params={"path": "relative/path"})

    assert res.status_code == 422, res.text


def test_browse_of_a_missing_directory_is_a_404(app: FastAPI, tmp_path: Path) -> None:
    res = TestClient(app).get(
        "/projects/browse", params={"path": str(tmp_path / "does-not-exist")}
    )

    assert res.status_code == 404, res.text


def test_a_missing_download_file_is_a_not_found_error(tmp_path: Path) -> None:
    with pytest.raises(NotFoundError) as exc:
        file_download_response(tmp_path / "gone.txt", "gone.txt", None)

    assert exc.value.detail == "File not found"
