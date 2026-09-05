"""Project-required run creation and keyed dispatch, end to end.

The pinning and payload rules run against a mocked client. The full lifecycle
runs a real run-workflow-local flow against a throwaway local git remote, with
only pixi faked (a trivial always-succeeds shim on PATH) so no real snakemake
executes.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.auth.authenticate import _auth_disabled_user_id
from pypsa_app.backend.database import new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import Project, SnakedispatchBackend
from pypsa_app.backend.services.project_workdir import project_dir
from pypsa_app.backend.tasks import run_hpc

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.prefect


def provisioned_dir(project_id) -> Path:
    """The workdir of a provisioned project, for a test holding only its id."""
    return project_dir(Project(id=uuid.UUID(str(project_id)), name="p"))


API = "/api/v1"
JSON = {"Accept": "application/json"}
WORKFLOW = "https://github.com/PyPSA/pypsa-eur"
OTHER_WORKFLOW = "https://github.com/PyPSA/pypsa-earth"


# --- pinning and payload, against a mocked client ------------------------


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((runs_router, "/runs"), (projects_router, "/projects"))


def add_backend(db: Session) -> SnakedispatchBackend:
    b = SnakedispatchBackend(name="local", url="http://local.invalid")
    db.add(b)
    db.commit()
    return b


def _mock_client(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """A Snakedispatch client for the wrapper flow to submit through.

    Submission now happens inside the flow (in the background), not on the
    route, so this patches ``client_for_backend`` rather than the registry.
    A terminal status lets each submission return without entering the flow's
    poll loop.
    """
    client = Mock()
    client.submit_job.side_effect = lambda _p: {
        "job_id": str(uuid.uuid4()),
        "status": "COMPLETED",
    }
    monkeypatch.setattr(run_hpc, "client_for_backend", lambda _backend: client)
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


def _pin_and_clone(project_id: str, workflow_url: str) -> None:
    """Pin the project directly and drop a marker clone on disk.

    Only ``has_workflow_clone``'s presence check needs satisfying here: these
    tests dispatch through a mocked Snakedispatch client, which never touches
    the local tree.
    """
    with new_session() as session:
        project = session.get(Project, uuid.UUID(project_id))
        project.workflow_url = workflow_url
        session.commit()
    (provisioned_dir(project_id) / ".git").mkdir(parents=True, exist_ok=True)


def test_missing_project_id_is_422(app: FastAPI, db: Session) -> None:
    add_backend(db)
    res = TestClient(app).post("/runs/", json={})

    assert res.status_code == 422


def test_unpinned_project_without_a_workspace_is_409(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_backend(db)
    _mock_client(monkeypatch)
    client = TestClient(app)
    project_id = _create_project(client)

    res = client.post("/runs/", json={"project_id": project_id})

    assert res.status_code == 409
    assert res.json()["detail"] == "project has no workflow; create a workspace first"


def test_pinned_project_without_a_clone_on_disk_is_409(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_backend(db)
    _mock_client(monkeypatch)
    client = TestClient(app)
    project_id = _create_project(client)
    with new_session() as session:
        project = session.get(Project, uuid.UUID(project_id))
        project.workflow_url = WORKFLOW
        session.commit()

    res = client.post("/runs/", json={"project_id": project_id})

    assert res.status_code == 409
    assert res.json()["detail"] == "project workspace is missing on disk"


def test_pinned_project_with_a_clone_dispatches_the_pinned_workflow(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_backend(db)
    mock = _mock_client(monkeypatch)
    client = TestClient(app)
    project_id = _create_project(client)
    _pin_and_clone(project_id, WORKFLOW)

    res = client.post("/runs/", json={"project_id": project_id})

    assert res.status_code == 201, res.text
    # Submission happens inside the flow, in the background.
    _wait_for_submit_calls(mock, 1)
    payload = mock.submit_job.call_args[0][0]
    assert payload["workflow"] == WORKFLOW
    assert payload["workdir_key"] == project_id
    # No trace of the retired cache/import machinery.
    for gone in ("cache", "cache_key", "cache_dirs", "import_networks", "local_path"):
        assert gone not in payload


def test_a_body_still_carrying_workflow_or_git_ref_changes_nothing(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``workflow`` and ``git_ref`` are gone from ``RunCreate``: an older
    client's body still carrying them is ignored, and a pinned project
    dispatches its own pinned workflow regardless of what the body claims."""
    add_backend(db)
    mock = _mock_client(monkeypatch)
    client = TestClient(app)
    project_id = _create_project(client)
    _pin_and_clone(project_id, WORKFLOW)

    res = client.post(
        "/runs/",
        json={
            "project_id": project_id,
            "workflow": OTHER_WORKFLOW,
            "git_ref": "some-branch",
        },
    )

    assert res.status_code == 201, res.text
    _wait_for_submit_calls(mock, 1)
    assert mock.submit_job.call_args[0][0]["workflow"] == WORKFLOW


# --- full lifecycle, against a real run-workflow-local flow ---------------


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
    """Pin the project to a fresh local git remote and clone it into the
    workdir directly, standing in for the workspace endpoint these tests
    don't exercise, then submit."""
    with new_session() as db:
        project = db.get(Project, uuid.UUID(project_id))
        if project.workflow_url is None:
            origin = _local_git_origin()
            clone = provisioned_dir(project_id)
            clone.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["git", "clone", origin, str(clone)], check=True, capture_output=True
            )
            head_sha = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=clone,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            project.workflow_url = origin
            project.workflow_sha = head_sha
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


def test_run_completes_and_records_git_state(local_app: TestClient) -> None:
    project_id = _create_project_full(local_app)
    run_id = _submit(local_app, project_id)

    assert _poll(local_app, run_id, "COMPLETED") == "COMPLETED"
    detail = local_app.get(f"{API}/runs/{run_id}", headers=JSON).json()
    clone = provisioned_dir(project_id)
    head_sha = subprocess.run(  # noqa: S603, S607
        ["git", "rev-parse", "HEAD"],
        cwd=clone,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert detail["git_sha"] == head_sha
    assert detail["git_dirty"] is False
    assert detail["project_id"] == project_id


def test_second_run_on_the_same_project_queues_then_completes(
    local_app: TestClient,
) -> None:
    project_id = _create_project_full(local_app)
    first = _submit(local_app, project_id)
    second = _submit(local_app, project_id)

    assert _poll(local_app, first, "COMPLETED") == "COMPLETED"
    assert _poll(local_app, second, "COMPLETED") == "COMPLETED"


def test_run_deletion_leaves_workdir_files_on_disk(local_app: TestClient) -> None:
    project_id = _create_project_full(local_app)
    run_id = _submit(local_app, project_id)
    _poll(local_app, run_id, "COMPLETED")

    # A file the run would have produced in the shared workdir.
    sentinel = provisioned_dir(project_id) / "results" / "out.csv"
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    sentinel.write_text("kept")

    res = local_app.delete(f"{API}/runs/{run_id}", headers=JSON)
    assert res.status_code == 200

    assert sentinel.read_text() == "kept"


# --- browse, download, upload, promote over HTTP --------------------------


def _write_workdir_file(project_id: str, rel: str, data: bytes) -> None:
    """Drop a file straight into the project workdir on disk."""
    dest = provisioned_dir(project_id) / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)


def _materialize_workspace(project_id: str) -> None:
    """Stand in for the clone: turn the project dir into a git checkout."""
    root = provisioned_dir(project_id)
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)


def test_workdir_lists_and_downloads_files(local_app: TestClient) -> None:
    project_id = _create_project_full(local_app)
    _write_workdir_file(project_id, "results/output.csv", b"a,b\n1,2\n")
    # App state and git internals sit dot-hidden inside the same checkout.
    _write_workdir_file(project_id, ".pypsa-app/project.json", b"{}")
    _write_workdir_file(project_id, ".git/config", b"x")

    listing = local_app.get(f"{API}/projects/{project_id}/workdir", headers=JSON)
    assert listing.status_code == 200, listing.text
    # Outputs sit at the root of the checkout, with no workflow/ level.
    assert listing.json()["path"] == ""
    assert [(e["path"], e["kind"]) for e in listing.json()["entries"]] == [
        ("results", "dir")
    ]

    sub = local_app.get(
        f"{API}/projects/{project_id}/workdir",
        params={"path": "results"},
        headers=JSON,
    )
    assert sub.status_code == 200, sub.text
    assert [e["path"] for e in sub.json()["entries"]] == ["results/output.csv"]

    dl = local_app.get(
        f"{API}/projects/{project_id}/workdir/results/output.csv", headers=JSON
    )
    assert dl.status_code == 200
    assert dl.content == b"a,b\n1,2\n"


def test_upload_lands_at_relative_path(local_app: TestClient) -> None:
    project_id = _create_project_full(local_app)
    _materialize_workspace(project_id)
    res = local_app.post(
        f"{API}/projects/{project_id}/workdir/files",
        headers=JSON,
        data={"path": "inputs/data.txt"},
        files={"file": ("data.txt", b"payload", "text/plain")},
    )
    assert res.status_code == 201, res.text
    assert res.json() == {
        "name": "data.txt",
        "path": "inputs/data.txt",
        "kind": "file",
        "size": 7,
    }
    on_disk = provisioned_dir(project_id) / "inputs" / "data.txt"
    assert on_disk.read_bytes() == b"payload"


def test_upload_to_networks_is_ordinary_repo_content(local_app: TestClient) -> None:
    project_id = _create_project_full(local_app)
    _materialize_workspace(project_id)

    res = local_app.post(
        f"{API}/projects/{project_id}/workdir/files",
        headers=JSON,
        data={"path": "networks/x.nc"},
        files={"file": ("x.nc", b"data", "application/octet-stream")},
    )

    assert res.status_code == 201, res.text
    assert res.json() == {
        "name": "x.nc",
        "path": "networks/x.nc",
        "kind": "file",
        "size": 4,
    }


def test_upload_before_the_workspace_exists_is_409(local_app: TestClient) -> None:
    project_id = _create_project_full(local_app)

    res = local_app.post(
        f"{API}/projects/{project_id}/workdir/files",
        headers=JSON,
        data={"path": "config.yaml"},
        files={"file": ("config.yaml", b"x", "text/plain")},
    )

    assert res.status_code == 409, res.text
    # An early write would leave the clone a non-empty target it refuses.
    assert not provisioned_dir(project_id).exists()


def test_traversal_rejected_on_read_and_write(local_app: TestClient) -> None:
    project_id = _create_project_full(local_app)
    _materialize_workspace(project_id)
    # Read escape via percent-encoded dot segments, which the URL keeps intact.
    read = local_app.get(
        f"{API}/projects/{project_id}/workdir/%2e%2e%2f%2e%2e%2fsecret",
        headers=JSON,
    )
    assert read.status_code == 403
    # Write escape via the form path field, untouched by URL normalization.
    write = local_app.post(
        f"{API}/projects/{project_id}/workdir/files",
        headers=JSON,
        data={"path": "../evil.txt"},
        files={"file": ("evil.txt", b"x", "text/plain")},
    )
    assert write.status_code == 403


def test_promote_creates_network_with_provenance(
    local_app: TestClient, nc_file: Path
) -> None:
    project_id = _create_project_full(local_app)
    run_id = _submit(local_app, project_id)
    _poll(local_app, run_id, "COMPLETED")
    _write_workdir_file(project_id, "results/net.nc", nc_file.read_bytes())

    res = local_app.post(
        f"{API}/projects/{project_id}/promote",
        headers=JSON,
        json={"path": "results/net.nc", "run_id": run_id},
    )
    assert res.status_code == 201, res.text
    net = res.json()
    assert net["source_run_id"] == run_id
    assert net["project_id"] == project_id

    # The promoted record lives under the app-owned dir, out of the checkout.
    networks_dir = provisioned_dir(project_id) / ".pypsa-app" / "networks"
    assert [child for child in networks_dir.iterdir() if child.is_dir()]

    # The promoted network's component data is queryable through network routes.
    comp = local_app.get(f"{API}/networks/{net['id']}/components/Bus", headers=JSON)
    assert comp.status_code == 200, comp.text
    assert comp.json()["total"] == 1


def test_promoting_the_same_output_twice_makes_two_networks(
    local_app: TestClient, nc_file: Path
) -> None:
    project_id = _create_project_full(local_app)
    _write_workdir_file(project_id, "results/net.nc", nc_file.read_bytes())
    first = local_app.post(
        f"{API}/projects/{project_id}/promote",
        headers=JSON,
        json={"path": "results/net.nc"},
    )
    assert first.status_code == 201, first.text

    # The same bytes under a different name are their own network, not a dedup.
    _write_workdir_file(project_id, "results/copy.nc", nc_file.read_bytes())
    second = local_app.post(
        f"{API}/projects/{project_id}/promote",
        headers=JSON,
        json={"path": "results/copy.nc"},
    )
    assert second.status_code == 201, second.text
    assert second.json()["id"] != first.json()["id"]


def test_promote_of_an_unsupported_file_is_422(local_app: TestClient) -> None:
    project_id = _create_project_full(local_app)
    _write_workdir_file(project_id, "results/output.csv", b"x")
    res = local_app.post(
        f"{API}/projects/{project_id}/promote",
        headers=JSON,
        json={"path": "results/output.csv"},
    )
    assert res.status_code == 422


def test_promote_with_foreign_run_is_422(local_app: TestClient, nc_file: Path) -> None:
    project_id = _create_project_full(local_app)
    other_id = _create_project_full(local_app)
    other_run = _submit(local_app, other_id)
    _poll(local_app, other_run, "COMPLETED")
    _write_workdir_file(project_id, "results/net.nc", nc_file.read_bytes())

    res = local_app.post(
        f"{API}/projects/{project_id}/promote",
        headers=JSON,
        json={"path": "results/net.nc", "run_id": other_run},
    )
    assert res.status_code == 422


def test_run_output_download_serves_a_workdir_file(local_app: TestClient) -> None:
    project_id = _create_project_full(local_app)
    run_id = _submit(local_app, project_id)
    _poll(local_app, run_id, "COMPLETED")
    _write_workdir_file(project_id, "results/output.csv", b"data")

    dl = local_app.get(f"{API}/runs/{run_id}/outputs/results/output.csv", headers=JSON)
    assert dl.status_code == 200
    assert dl.content == b"data"
