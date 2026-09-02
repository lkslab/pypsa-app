"""Ground-truth pinning, ref guard, and lazy repair, end to end.

The pin fills from the first run's git_sha and never moves, the run route
rejects a ref that does not match the pin, and ensure_ground_truth repairs a
missing pin off the clone HEAD. The full lifecycle runs through the ASGI-mounted
snakedispatch with the ComputeBackend stubbed so no real snakemake executes.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.auth.authenticate import _auth_disabled_user_id
from pypsa_app.backend.database import new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import Project, SnakedispatchBackend
from pypsa_app.backend.services import project_workdir, workdir_git
from pypsa_app.backend.services.project_workdir import project_dir
from pypsa_app.backend.services.workspace import clone_workspace, ensure_ground_truth
from pypsa_app.backend.tasks import run_flows


def provisioned_dir(project_id) -> Path:
    """The workdir of a provisioned project, for a test holding only its id."""
    return project_dir(Project(id=uuid.UUID(str(project_id)), name="p"))


API = "/api/v1"
JSON = {"Accept": "application/json"}
WORKFLOW = "https://github.com/PyPSA/pypsa-eur"


# --- ref guard and payload, against a mocked client ----------------------


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((runs_router, "/runs"), (projects_router, "/projects"))


def add_backend(db) -> SnakedispatchBackend:
    b = SnakedispatchBackend(name="local", url="http://local.invalid")
    db.add(b)
    db.commit()
    return b


def _mock_client(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """A Snakedispatch client for the wrapper flow to submit through.

    Submission now happens inside the flow (in the background), not on the
    route, so this patches ``client_for_backend`` rather than the registry. A
    terminal status lets each submission return without entering the flow's
    poll loop.
    """
    client = Mock()
    client.submit_job.side_effect = lambda _p: {
        "job_id": str(uuid.uuid4()),
        "status": "COMPLETED",
    }
    monkeypatch.setattr(run_flows, "client_for_backend", lambda _backend: client)
    return client


def _create_project(client: TestClient) -> str:
    res = client.post("/projects/", json={"name": "p"})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _wait_for_submit_calls(mock: Mock, count: int, timeout: float = 5.0) -> None:
    """Block until the flow's background submission has run ``count`` times."""
    deadline = time.monotonic() + timeout
    while mock.submit_job.call_count < count:
        if time.monotonic() > deadline:
            msg = f"submit_job was called {mock.submit_job.call_count} times, expected {count}"
            raise AssertionError(msg)
        time.sleep(0.02)


def _pin_project(project_id: str, sha: str, ref: str | None = None) -> None:
    with new_session() as db:
        project = db.get(Project, uuid.UUID(project_id))
        project.workflow_sha = sha
        project.workflow_ref = ref
        db.commit()


def test_run_with_matching_ref_dispatches_without_git_ref(
    app: FastAPI, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_backend(db)
    mock = _mock_client(monkeypatch)
    client = TestClient(app)
    project_id = _create_project(client)
    _pin_project(project_id, "abc123", ref="main")

    res = client.post(
        "/runs/",
        json={"project_id": project_id, "workflow": WORKFLOW, "git_ref": "main"},
    )
    assert res.status_code == 201, res.text

    _wait_for_submit_calls(mock, 1)
    payload = mock.submit_job.call_args[0][0]
    assert "git_ref" not in payload


def test_run_without_ref_dispatches_without_git_ref(
    app: FastAPI, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_backend(db)
    mock = _mock_client(monkeypatch)
    client = TestClient(app)
    project_id = _create_project(client)
    _pin_project(project_id, "abc123", ref="main")

    res = client.post("/runs/", json={"project_id": project_id, "workflow": WORKFLOW})
    assert res.status_code == 201, res.text
    _wait_for_submit_calls(mock, 1)
    assert "git_ref" not in mock.submit_job.call_args[0][0]


def test_run_with_mismatching_ref_is_409_with_pin(
    app: FastAPI, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_backend(db)
    _mock_client(monkeypatch)
    client = TestClient(app)
    project_id = _create_project(client)
    _pin_project(project_id, "abc123", ref="main")

    res = client.post(
        "/runs/",
        json={"project_id": project_id, "workflow": WORKFLOW, "git_ref": "feature"},
    )
    assert res.status_code == 409, res.text
    assert "main" in res.json()["detail"]


def test_run_with_ref_equal_to_sha_is_accepted(
    app: FastAPI, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_backend(db)
    _mock_client(monkeypatch)
    client = TestClient(app)
    project_id = _create_project(client)
    _pin_project(project_id, "abc123", ref=None)

    res = client.post(
        "/runs/",
        json={"project_id": project_id, "workflow": WORKFLOW, "git_ref": "abc123"},
    )
    assert res.status_code == 201, res.text


def test_mismatch_message_falls_back_to_sha_when_no_ref(
    app: FastAPI, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_backend(db)
    _mock_client(monkeypatch)
    client = TestClient(app)
    project_id = _create_project(client)
    _pin_project(project_id, "abc123", ref=None)

    res = client.post(
        "/runs/",
        json={"project_id": project_id, "workflow": WORKFLOW, "git_ref": "feature"},
    )
    assert res.status_code == 409, res.text
    assert "abc123" in res.json()["detail"]


def test_run_with_ref_on_unpinned_project_is_409_without_none(
    app: FastAPI, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_backend(db)
    _mock_client(monkeypatch)
    client = TestClient(app)
    project_id = _create_project(client)

    res = client.post(
        "/runs/",
        json={"project_id": project_id, "workflow": WORKFLOW, "git_ref": "feature"},
    )
    assert res.status_code == 409, res.text
    detail = res.json()["detail"]
    assert "None" not in detail
    assert "no ground truth pinned" in detail


# --- ensure_ground_truth, against a stubbed clone ------------------------


def test_ensure_ground_truth_returns_existing_pin(app: FastAPI, db) -> None:
    project = Project(user_id=_only_user(db), name="p", workflow_sha="pinned")
    db.add(project)
    db.commit()

    assert ensure_ground_truth(db, project) == "pinned"


def test_ensure_ground_truth_repairs_from_clone_head(
    app: FastAPI, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A clone always implies a pinned URL, so the retroactive repair sets sha only.
    project = Project(user_id=_only_user(db), name="p", workflow_url=WORKFLOW)
    db.add(project)
    db.commit()

    monkeypatch.setattr(project_workdir, "has_workflow_clone", lambda _p: True)
    monkeypatch.setattr(workdir_git, "head_sha", lambda _p: "headsha")

    assert ensure_ground_truth(db, project) == "headsha"
    with new_session() as fresh:
        assert fresh.get(Project, project.id).workflow_sha == "headsha"


def test_ensure_ground_truth_none_when_url_unset_mid_clone(
    app: FastAPI, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A fresh workspace mid-creation. The clone dir exists but the atomic
    # url+ref+sha pin has not committed yet. Repairing sha alone here would
    # publish a sha with a None url, so it must write nothing and return None.
    project = Project(user_id=_only_user(db), name="p")
    db.add(project)
    db.commit()

    monkeypatch.setattr(project_workdir, "has_workflow_clone", lambda _p: True)
    monkeypatch.setattr(workdir_git, "head_sha", lambda _p: "headsha")

    assert ensure_ground_truth(db, project) is None
    with new_session() as fresh:
        assert fresh.get(Project, project.id).workflow_sha is None


def test_ensure_ground_truth_none_without_clone(
    app: FastAPI, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = Project(user_id=_only_user(db), name="p")
    db.add(project)
    db.commit()

    monkeypatch.setattr(project_workdir, "has_workflow_clone", lambda _p: False)

    assert ensure_ground_truth(db, project) is None
    with new_session() as fresh:
        assert fresh.get(Project, project.id).workflow_sha is None


def _only_user(db) -> uuid.UUID:
    from pypsa_app.backend.models import User  # noqa: PLC0415

    return db.query(User).first().id


# --- clone_workspace, against a real local git repo ----------------------


def _make_local_repo(tmp_path, *, branch: str = "master") -> str:
    """A tiny local git repo on ``branch``, usable as a clone source."""
    repo = tmp_path / "origin"
    repo.mkdir()

    def g(*args: str) -> None:
        subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=repo,
            check=True,
            capture_output=True,
        )

    g("init", "-b", branch)
    g("-c", "user.email=t@t", "-c", "user.name=t", "commit", "--allow-empty", "-m", "i")
    (repo / "Snakefile").write_text("rule all:\n    input: []\n")
    g("add", "-A")
    g("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", "add snakefile")
    return str(repo)


def test_clone_workspace_pins_url_ref_and_sha(app: FastAPI, db, tmp_path) -> None:
    repo = _make_local_repo(tmp_path)
    project = Project(user_id=_only_user(db), name="p")
    db.add(project)
    db.commit()
    project_id = project.id

    sha = clone_workspace(project_id, repo, "master")

    assert re.fullmatch(r"[0-9a-f]{40}", sha)
    assert sha != "master"
    assert (provisioned_dir(project_id) / ".git").is_dir()
    with new_session() as fresh:
        pinned = fresh.get(Project, project_id)
        assert pinned.workflow_url == repo
        assert pinned.workflow_ref == "master"
        assert pinned.workflow_sha == sha


def test_clone_workspace_is_idempotent_once(app: FastAPI, db, tmp_path) -> None:
    repo = _make_local_repo(tmp_path)
    project = Project(user_id=_only_user(db), name="p")
    db.add(project)
    db.commit()
    project_id = project.id

    first = clone_workspace(project_id, repo, "master")
    # A second attempt, even with a divergent url, never moves the first pin.
    again = clone_workspace(project_id, "https://example.com/other", None)

    assert again == first
    with new_session() as fresh:
        pinned = fresh.get(Project, project_id)
        assert pinned.workflow_url == repo
        assert pinned.workflow_sha == first


# --- workspace routes, against a stubbed clone ---------------------------


@pytest.fixture
def clone_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    """Patch LocalBackend so prepare_keyed materializes a real git repo in place."""
    from snakedispatch.backends.base import KeyedPrepareResult  # noqa: PLC0415

    class _Stub:
        def __init__(self, config: object) -> None:
            self._root = config.workdir_root

        async def prepare_keyed(
            self,
            *,
            job_id: str,
            workdir_key: str,
            workflow_url: str,
            git_ref: str | None,
        ) -> object:
            clone = Path(self._root) / workdir_key
            clone.mkdir(parents=True, exist_ok=True)

            def g(*args: str) -> str:
                return subprocess.run(  # noqa: S603
                    ["git", *args],  # noqa: S607
                    cwd=clone,
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout.strip()

            g("init", "-b", "main")
            g(
                "-c",
                "user.email=t@t",
                "-c",
                "user.name=t",
                "commit",
                "--allow-empty",
                "-m",
                "i",
            )
            (clone / ".git" / "info" / "exclude").write_text(".pypsa-app/\n")
            sha = g("rev-parse", "HEAD")
            return KeyedPrepareResult(
                work_dir=str(clone), git_ref=git_ref, git_sha=sha, git_dirty=False
            )

    monkeypatch.setattr("snakedispatch.backends.local.LocalBackend", _Stub)


def _wait_ready(client: TestClient, project_id: str) -> dict:
    # Generous budget. The clone runs in a single-worker pool, so under suite
    # load it may queue briefly behind another test's task before running.
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        res = client.get(f"/projects/{project_id}/workspace")
        assert res.status_code == 200, res.text
        body = res.json()
        if body["status"] == "ready" and body["workflow_sha"]:
            return body
        time.sleep(0.05)
    raise AssertionError("workspace never became ready")


def test_create_workspace_clones_pins_and_reports_ready(
    app: FastAPI, clone_stub: None
) -> None:
    client = TestClient(app)
    project_id = _create_project(client)

    res = client.post(
        f"/projects/{project_id}/workspace",
        json={"workflow": WORKFLOW, "ref": "main"},
    )
    assert res.status_code == 202, res.text
    assert "task_id" in res.json()

    status = _wait_ready(client, project_id)
    assert status["workflow_url"] == WORKFLOW
    assert status["workflow_ref"] == "main"
    assert re.fullmatch(r"[0-9a-f]{40}", status["workflow_sha"])


def test_materialized_workspace_is_the_checkout_with_an_app_dir(
    app: FastAPI, clone_stub: None
) -> None:
    client = TestClient(app)
    project_id = _create_project(client)

    client.post(f"/projects/{project_id}/workspace", json={"workflow": WORKFLOW})
    _wait_ready(client, project_id)

    # The checkout is the project dir itself, no workflow/ level anywhere.
    assert (provisioned_dir(project_id) / ".git").is_dir()
    assert not (provisioned_dir(project_id) / "workflow").exists()
    # The app dir carries the project identity and stays out of the listing.
    identity = provisioned_dir(project_id) / ".pypsa-app" / "project.json"
    assert json.loads(identity.read_text()) == {"project_id": project_id}
    listing = client.get(f"/projects/{project_id}/workdir")
    assert listing.json()["entries"] == []


def test_workspace_edit_shows_up_in_the_diff_and_the_listing(
    app: FastAPI, clone_stub: None
) -> None:
    client = TestClient(app)
    project_id = _create_project(client)
    client.post(f"/projects/{project_id}/workspace", json={"workflow": WORKFLOW})
    _wait_ready(client, project_id)

    res = client.post(
        f"/projects/{project_id}/workdir/files",
        data={"path": "results/output.txt"},
        files={"file": ("output.txt", b"done\n", "text/plain")},
    )
    assert res.status_code == 201, res.text

    listing = client.get(
        f"/projects/{project_id}/workdir", params={"path": "results"}
    ).json()
    assert [e["path"] for e in listing["entries"]] == ["results/output.txt"]
    body = client.get(f"/projects/{project_id}/diff").json()
    assert [f["path"] for f in body["files"]] == ["results/output.txt"]


def test_second_create_workspace_is_409(app: FastAPI, clone_stub: None) -> None:
    client = TestClient(app)
    project_id = _create_project(client)
    client.post(f"/projects/{project_id}/workspace", json={"workflow": WORKFLOW})
    _wait_ready(client, project_id)

    res = client.post(f"/projects/{project_id}/workspace", json={"workflow": WORKFLOW})
    assert res.status_code == 409, res.text


def test_create_workspace_conflicting_url_is_409(app: FastAPI, db) -> None:
    client = TestClient(app)
    project_id = _create_project(client)
    _pin_project(project_id, "abc123")
    with new_session() as fresh:
        fresh.get(Project, uuid.UUID(project_id)).workflow_url = WORKFLOW
        fresh.commit()
    # workflow_sha is set by _pin_project, so clear it to isolate the url conflict.
    with new_session() as fresh:
        fresh.get(Project, uuid.UUID(project_id)).workflow_sha = None
        fresh.commit()

    res = client.post(
        f"/projects/{project_id}/workspace",
        json={"workflow": "https://github.com/other/repo"},
    )
    assert res.status_code == 409, res.text


def test_create_workspace_non_url_is_422(app: FastAPI) -> None:
    client = TestClient(app)
    project_id = _create_project(client)

    res = client.post(
        f"/projects/{project_id}/workspace", json={"workflow": "not-a-url"}
    )
    assert res.status_code == 422, res.text


def test_create_workspace_501_without_runs_deps(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "pypsa_app.backend.api.routes.projects.runs_deps_installed", lambda: False
    )
    client = TestClient(app)
    project_id = _create_project(client)

    res = client.post(f"/projects/{project_id}/workspace", json={"workflow": WORKFLOW})
    assert res.status_code == 501, res.text


def test_get_workspace_absent_when_never_materialized(app: FastAPI) -> None:
    client = TestClient(app)
    project_id = _create_project(client)

    res = client.get(f"/projects/{project_id}/workspace")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "absent"
    assert body["workflow_url"] is None
    assert body["workflow_sha"] is None


def test_run_creation_succeeds_after_workspace_created(
    app: FastAPI, db, clone_stub: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Agent-first flow. Materialize the workspace, then a run needs no workflow."""
    add_backend(db)
    mock = _mock_client(monkeypatch)
    client = TestClient(app)
    project_id = _create_project(client)
    client.post(f"/projects/{project_id}/workspace", json={"workflow": WORKFLOW})
    _wait_ready(client, project_id)

    # No workflow in the body. The earlier workspace pin is the only source.
    res = client.post("/runs/", json={"project_id": project_id})
    assert res.status_code == 201, res.text
    _wait_for_submit_calls(mock, 1)
    assert mock.submit_job.call_args[0][0]["workflow"] == WORKFLOW


# --- diff endpoints, against a real clone -------------------------------


def _project_row(project_id) -> Project:
    """The Project row the store resolves a workdir from."""
    with new_session() as db:
        row = db.get(Project, project_id)
        db.expunge(row)
        return row


def _git_wt(project_id, *args: str) -> str:
    """Run a git command in the project's working tree."""
    return subprocess.run(  # noqa: S603
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],  # noqa: S607
        cwd=provisioned_dir(project_id),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _cloned_project(db, tmp_path, *, visibility=None) -> uuid.UUID:
    """A project with a real workflow clone (a committed Snakefile) and a pin."""
    project = Project(user_id=_only_user(db), name="p")
    if visibility is not None:
        project.visibility = visibility
    db.add(project)
    db.commit()
    project_id = project.id
    repo = _make_local_repo(tmp_path)
    clone_workspace(project_id, repo, "master")
    return project_id


def test_diff_clean_workspace_is_empty(app: FastAPI, db, tmp_path) -> None:
    project_id = _cloned_project(db, tmp_path)
    client = TestClient(app)

    res = client.get(f"/projects/{project_id}/diff")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["files"] == []
    # A clean tree snapshots to the pinned tree, so the two SHAs are equal.
    assert body["from_tree"] == body["to_tree"]


def test_diff_tracked_edit_is_modified_with_counts(app: FastAPI, db, tmp_path) -> None:
    project_id = _cloned_project(db, tmp_path)
    snakefile = provisioned_dir(project_id) / "Snakefile"
    snakefile.write_text("rule all:\n    input: []\n    output: []\n")
    client = TestClient(app)

    res = client.get(f"/projects/{project_id}/diff")
    assert res.status_code == 200, res.text
    body = res.json()
    entry = next(f for f in body["files"] if f["path"] == "Snakefile")
    assert entry["status"] == "modified"
    assert entry["additions"] == 1 and entry["deletions"] == 0

    patch = client.get(
        f"/projects/{project_id}/diff/file",
        params={"path": "Snakefile", "from": body["from_tree"], "to": body["to_tree"]},
    )
    assert patch.status_code == 200, patch.text
    assert "output: []" in patch.text
    assert patch.headers["content-type"].startswith("text/plain")


def test_diff_untracked_file_is_added(app: FastAPI, db, tmp_path) -> None:
    project_id = _cloned_project(db, tmp_path)
    (provisioned_dir(project_id) / "new.txt").write_text("hello\n")
    client = TestClient(app)

    res = client.get(f"/projects/{project_id}/diff")
    body = res.json()
    entry = next(f for f in body["files"] if f["path"] == "new.txt")
    assert entry["status"] == "added"

    patch = client.get(
        f"/projects/{project_id}/diff/file",
        params={"path": "new.txt", "from": body["from_tree"], "to": body["to_tree"]},
    )
    assert patch.status_code == 200, patch.text
    assert "new file mode" in patch.text
    assert "+hello" in patch.text


def test_diff_deletion_is_deleted(app: FastAPI, db, tmp_path) -> None:
    project_id = _cloned_project(db, tmp_path)
    (provisioned_dir(project_id) / "Snakefile").unlink()
    client = TestClient(app)

    body = client.get(f"/projects/{project_id}/diff").json()
    entry = next(f for f in body["files"] if f["path"] == "Snakefile")
    assert entry["status"] == "deleted"


def test_diff_omits_ignored_files_and_the_app_dir(app: FastAPI, db, tmp_path) -> None:
    project_id = _cloned_project(db, tmp_path)
    wd = provisioned_dir(project_id)
    (wd / ".gitignore").write_text("ignored/\n")
    (wd / "ignored").mkdir()
    (wd / "ignored" / "out.csv").write_text("x\n")
    # Control files and app state live in the git-excluded app dir.
    control = provisioned_dir(project_id) / ".pypsa-app"
    control.mkdir(exist_ok=True)
    (control / ".pid").write_text("123\n")
    (wd / "keep.txt").write_text("k\n")
    client = TestClient(app)

    body = client.get(f"/projects/{project_id}/diff").json()
    paths = {f["path"] for f in body["files"]}
    assert "keep.txt" in paths
    assert "ignored/out.csv" not in paths
    assert not any(path.startswith(".pypsa-app/") for path in paths)


def test_diff_explicit_from_to_replays_historical_delta(
    app: FastAPI, db, tmp_path
) -> None:
    project_id = _cloned_project(db, tmp_path)
    snakefile = provisioned_dir(project_id) / "Snakefile"
    snakefile.write_text("rule all:\n    input: [1]\n")
    tree1 = workdir_git.snapshot_tree(_project_row(project_id))
    snakefile.write_text("rule all:\n    input: [1, 2]\n")
    tree2 = workdir_git.snapshot_tree(_project_row(project_id))
    client = TestClient(app)

    res = client.get(
        f"/projects/{project_id}/diff", params={"from": tree1, "to": tree2}
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["from_tree"] == tree1 and body["to_tree"] == tree2
    entry = next(f for f in body["files"] if f["path"] == "Snakefile")
    assert entry["status"] == "modified"


def test_diff_file_404s_on_untouched_path(app: FastAPI, db, tmp_path) -> None:
    project_id = _cloned_project(db, tmp_path)
    (provisioned_dir(project_id) / "new.txt").write_text("hello\n")
    client = TestClient(app)
    body = client.get(f"/projects/{project_id}/diff").json()

    res = client.get(
        f"/projects/{project_id}/diff/file",
        params={"path": "Snakefile", "from": body["from_tree"], "to": body["to_tree"]},
    )
    assert res.status_code == 404, res.text


def test_diff_invalid_sha_is_422(app: FastAPI, db, tmp_path) -> None:
    project_id = _cloned_project(db, tmp_path)
    client = TestClient(app)

    res = client.get(
        f"/projects/{project_id}/diff", params={"from": "deadbeef", "to": "HEAD"}
    )
    assert res.status_code == 422, res.text


def test_diff_without_clone_is_404(app: FastAPI, db) -> None:
    project = Project(user_id=_only_user(db), name="p")
    db.add(project)
    db.commit()
    client = TestClient(app)

    assert client.get(f"/projects/{project.id}/diff").status_code == 404
    file_res = client.get(
        f"/projects/{project.id}/diff/file",
        params={"path": "x", "from": "a", "to": "b"},
    )
    assert file_res.status_code == 404


def test_diff_readable_by_stranger_on_public_project(
    app: FastAPI, db, tmp_path
) -> None:
    from pypsa_app.backend.models import User, UserRole, Visibility  # noqa: PLC0415

    project_id = _cloned_project(db, tmp_path, visibility=Visibility.PUBLIC)
    (provisioned_dir(project_id) / "new.txt").write_text("hello\n")

    stranger = User(username="stranger", role=UserRole.USER)
    db.add(stranger)
    db.commit()
    stranger_id = stranger.id

    async def _override() -> User:
        with new_session() as s:
            return s.get(User, stranger_id)

    app.dependency_overrides[get_current_user_optional] = _override

    res = TestClient(app).get(f"/projects/{project_id}/diff")
    assert res.status_code == 200, res.text
    assert any(f["path"] == "new.txt" for f in res.json()["files"])


# --- semantic config deviations, against a real clone -------------------


_STOCK_DEFAULT = (
    "solving:\n"
    "  solver:\n"
    "    name: gurobi\n"
    "    threads: 4\n"
    "  mem_mb: 8000\n"
    "countries:\n"
    "- DE\n"
    "- FR\n"
    "run:\n"
    "  name: base\n"
)

# A user config that overrides only the solver name.
_GLPK_SNAPSHOT = "solving:\n  solver:\n    name: glpk\n"
_GLPK_DEVIATION = {
    "path": "solving.solver.name",
    "default": "gurobi",
    "current": "glpk",
}


def _make_config_repo(tmp_path, *, with_default: bool = True) -> str:
    """A local repo whose committed tree carries a stock default config."""
    repo = tmp_path / "cfg-origin"
    repo.mkdir()

    def g(*args: str) -> None:
        subprocess.run(
            ["git", *args],
            cwd=repo,
            check=True,
            capture_output=True,
        )

    g("init", "-b", "master")
    (repo / "Snakefile").write_text("rule all:\n    input: []\n")
    if with_default:
        (repo / "config").mkdir()
        (repo / "config" / "config.default.yaml").write_text(_STOCK_DEFAULT)
    g("add", "-A")
    g("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", "init")
    return str(repo)


def _cloned_config_project(db, tmp_path, *, with_default: bool = True) -> uuid.UUID:
    """A project cloned from a repo whose pin carries the stock default config."""
    project = Project(user_id=_only_user(db), name="p")
    db.add(project)
    db.commit()
    project_id = project.id
    repo = _make_config_repo(tmp_path, with_default=with_default)
    clone_workspace(project_id, repo, "master")
    return project_id


def _add_run(
    project_id,
    *,
    config_snapshot: str | None,
    configfile: str | None = "config/mine.yaml",
) -> uuid.UUID:
    """Insert a completed run row with a frozen config snapshot."""
    from pypsa_app.backend.models import Run, RunStatus

    run_id = uuid.uuid4()
    with new_session() as db:
        run = Run(
            id=run_id,
            user_id=_only_user(db),
            project_id=project_id,
            workflow=WORKFLOW,
            configfile=configfile,
            config_snapshot=config_snapshot,
            status=RunStatus.COMPLETED,
        )
        db.add(run)
        db.commit()
    return run_id


def test_run_deviations_returns_only_changed_keys(app: FastAPI, db, tmp_path) -> None:
    project_id = _cloned_config_project(db, tmp_path)
    run_id = _add_run(project_id, config_snapshot=_GLPK_SNAPSHOT)
    client = TestClient(app)

    res = client.get(f"/runs/{run_id}/config/deviations")
    assert res.status_code == 200, res.text
    body = res.json()
    assert re.fullmatch(r"[0-9a-f]{40}", body["base_sha"])
    assert body["configfile"] == "config/mine.yaml"
    assert body["default_config_path"] == "config/config.default.yaml"
    assert body["deviations"] == [_GLPK_DEVIATION]


def test_run_deviations_use_frozen_snapshot(app: FastAPI, db, tmp_path) -> None:
    project_id = _cloned_config_project(db, tmp_path)
    run_id = _add_run(project_id, config_snapshot=_GLPK_SNAPSHOT)
    # Mutate the working-tree default. The run reads the pin + frozen snapshot.
    default = provisioned_dir(project_id) / "config" / "config.default.yaml"
    default.write_text(_GLPK_SNAPSHOT)
    client = TestClient(app)

    body = client.get(f"/runs/{run_id}/config/deviations").json()
    assert body["deviations"] == [_GLPK_DEVIATION]


def test_run_deviations_404_without_snapshot(app: FastAPI, db, tmp_path) -> None:
    project_id = _cloned_config_project(db, tmp_path)
    run_id = _add_run(project_id, config_snapshot=None)
    client = TestClient(app)

    res = client.get(f"/runs/{run_id}/config/deviations")
    assert res.status_code == 404, res.text


def test_run_deviations_404_without_project(app: FastAPI, db) -> None:
    run_id = _add_run(None, config_snapshot="a: 1\n")
    client = TestClient(app)

    res = client.get(f"/runs/{run_id}/config/deviations")
    assert res.status_code == 404, res.text


def test_run_deviations_404_without_pin(app: FastAPI, db) -> None:
    project = Project(user_id=_only_user(db), name="p")
    db.add(project)
    db.commit()
    run_id = _add_run(project.id, config_snapshot="a: 1\n")
    client = TestClient(app)

    res = client.get(f"/runs/{run_id}/config/deviations")
    assert res.status_code == 404, res.text


def test_run_deviations_404_when_default_absent_at_pin(
    app: FastAPI, db, tmp_path
) -> None:
    project_id = _cloned_config_project(db, tmp_path, with_default=False)
    run_id = _add_run(project_id, config_snapshot="a: 1\n")
    client = TestClient(app)

    res = client.get(f"/runs/{run_id}/config/deviations")
    assert res.status_code == 404, res.text


def test_workspace_deviations_reflect_live_edit(app: FastAPI, db, tmp_path) -> None:
    project_id = _cloned_config_project(db, tmp_path)
    mine = provisioned_dir(project_id) / "config" / "mine.yaml"
    mine.write_text(_GLPK_SNAPSHOT)
    client = TestClient(app)

    body = client.get(
        f"/projects/{project_id}/config/deviations",
        params={"configfile": "config/mine.yaml"},
    ).json()
    assert body["deviations"] == [_GLPK_DEVIATION]

    # A live edit changes the answer, since the workspace side is the live file.
    mine.write_text("solving:\n  solver:\n    name: cplex\n")
    body = client.get(
        f"/projects/{project_id}/config/deviations",
        params={"configfile": "config/mine.yaml"},
    ).json()
    assert body["deviations"][0]["current"] == "cplex"


def test_workspace_deviations_baseline_stays_at_pin(app: FastAPI, db, tmp_path) -> None:
    project_id = _cloned_config_project(db, tmp_path)
    default = provisioned_dir(project_id) / "config" / "config.default.yaml"
    client = TestClient(app)

    # The working-tree default equals the pin, so diffing it against itself is empty.
    body = client.get(
        f"/projects/{project_id}/config/deviations",
        params={"configfile": "config/config.default.yaml"},
    ).json()
    assert body["deviations"] == []

    # Editing the working-tree default must not move the baseline. It still
    # reads from the pin, so the live edit now shows up as a deviation.
    default.write_text(_GLPK_SNAPSHOT)
    body = client.get(
        f"/projects/{project_id}/config/deviations",
        params={"configfile": "config/config.default.yaml"},
    ).json()
    assert body["deviations"] == [_GLPK_DEVIATION]


def test_workspace_deviations_404_without_clone(app: FastAPI, db) -> None:
    project = Project(user_id=_only_user(db), name="p")
    db.add(project)
    db.commit()
    client = TestClient(app)

    res = client.get(
        f"/projects/{project.id}/config/deviations",
        params={"configfile": "config/mine.yaml"},
    )
    assert res.status_code == 404, res.text


def test_workspace_deviations_404_when_default_absent(
    app: FastAPI, db, tmp_path
) -> None:
    project_id = _cloned_config_project(db, tmp_path, with_default=False)
    (provisioned_dir(project_id) / "mine.yaml").write_text("a: 1\n")
    client = TestClient(app)

    res = client.get(
        f"/projects/{project_id}/config/deviations",
        params={"configfile": "mine.yaml"},
    )
    assert res.status_code == 404, res.text


def test_workspace_deviations_404_when_configfile_missing(
    app: FastAPI, db, tmp_path
) -> None:
    project_id = _cloned_config_project(db, tmp_path)
    client = TestClient(app)

    res = client.get(
        f"/projects/{project_id}/config/deviations",
        params={"configfile": "config/nope.yaml"},
    )
    assert res.status_code == 404, res.text


# --- full lifecycle: run-first pinning -----------------------------------


@pytest.fixture
def local_app(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """A local-mode app whose runs execute the real run-workflow-local flow.

    A trivial always-succeeds pixi shim goes on PATH, so a submitted run
    reaches COMPLETED without needing pixi or snakemake installed.
    """
    bindir = tmp_path / "bin"
    bindir.mkdir()
    shim = bindir / "pixi"
    shim.write_text("#!/bin/bash\nexit 0\n")
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")

    monkeypatch.setattr(settings_module.settings, "mode", "local")
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(
        settings_module.settings, "database_url", f"sqlite:///{tmp_path}/test.db"
    )
    _auth_disabled_user_id.cache_clear()
    with TestClient(create_app()) as client:
        yield client


def _create_project_full(client: TestClient) -> str:
    res = client.post(f"{API}/projects/", headers=JSON, json={"name": "p"})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _local_git_origin() -> str:
    """A throwaway git remote with one commit, for a local run to clone."""
    repo = Path(tempfile.mkdtemp(prefix="pypsa-app-test-origin-"))
    for args in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "t@example.invalid"],
        ["git", "config", "user.name", "t"],
    ):
        subprocess.run(args, cwd=repo, check=True, capture_output=True)  # noqa: S603
    (repo / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)  # noqa: S603, S607
    subprocess.run(  # noqa: S603, S607
        ["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True
    )
    return str(repo)


def _submit(client: TestClient, project_id: str) -> str:
    """Pin the project to a fresh local git remote on its first run, then submit."""
    with new_session() as db:
        project = db.get(Project, uuid.UUID(project_id))
        if project.workflow_url is None:
            project.workflow_url = _local_git_origin()
            db.commit()
    res = client.post(f"{API}/runs/", headers=JSON, json={"project_id": project_id})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _poll(client: TestClient, run_id: str, target: str) -> str:
    status = ""
    for _ in range(100):
        res = client.get(f"{API}/runs/{run_id}", headers=JSON)
        assert res.status_code == 200, res.text
        status = res.json()["status"]
        if status == target:
            return status
        time.sleep(0.05)
    return status


def test_first_completed_run_pins_workflow_sha(local_app: TestClient) -> None:
    project_id = _create_project_full(local_app)
    run_id = _submit(local_app, project_id)
    assert _poll(local_app, run_id, "COMPLETED") == "COMPLETED"

    clone = project_workdir.project_dir(_project_row(uuid.UUID(project_id)))
    head_sha = subprocess.run(  # noqa: S603, S607
        ["git", "rev-parse", "HEAD"],
        cwd=clone,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    project = local_app.get(f"{API}/projects/{project_id}", headers=JSON)
    assert project.json()["workflow_sha"] == head_sha


def test_second_run_never_moves_the_pin(local_app: TestClient) -> None:
    project_id = _create_project_full(local_app)
    first = _submit(local_app, project_id)
    _poll(local_app, first, "COMPLETED")

    # Force a divergent pin so a second write would be visible.
    _pin_project(project_id, "pinned-first")

    second = _submit(local_app, project_id)
    _poll(local_app, second, "COMPLETED")

    project = local_app.get(f"{API}/projects/{project_id}", headers=JSON)
    assert project.json()["workflow_sha"] == "pinned-first"
