"""Project-required run creation and keyed dispatch, end to end.

The pinning and payload rules run against a fake compute backend. The full
lifecycle runs the real run flow against a throwaway local git remote, with
only pixi faked (a trivial always-succeeds shim on PATH) so no real snakemake
executes.
"""

from __future__ import annotations

import os
import subprocess
import time
import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

import pypsa_app.backend.settings as settings_module
from agent.errors import ErrorCode
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.auth.authenticate import _auth_disabled_user_id
from pypsa_app.backend.database import new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Project,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.projects import git as workdir_git
from pypsa_app.backend.services.projects.workdir import project_dir
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.services.runs import limits as limits_module
from runner.models import JobStatusResponse
from tests.helpers.compute import (
    FakeComputeBackend,
    install_fake_backend,
    wait_for_create_calls,
)
from tests.helpers.flows import create_project, create_project_full, local_git_origin
from tests.helpers.git import mark_checkout

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.prefect


def provisioned_dir(project_id) -> Path:
    """The workdir of a provisioned project, for a test holding only its id."""
    return project_dir(Project(id=uuid.UUID(str(project_id)), name="p"))


API = "/api/v1"
JSON = {"Accept": "application/json"}
WORKFLOW = "https://github.com/PyPSA/pypsa-eur"
OTHER_WORKFLOW = "https://github.com/PyPSA/pypsa-earth"


# --- pinning and payload, against a fake compute backend -----------------


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((runs_router, "/runs"), (projects_router, "/projects"))


def add_backend(app: FastAPI, db: Session) -> ComputeBackendRow:
    b = ComputeBackendRow(name="local", type=BackendType.LOCAL)
    db.add(b)
    db.commit()
    app.state.backend_registry.register(b)
    return b


def _terminal_backend(monkeypatch: pytest.MonkeyPatch) -> FakeComputeBackend:
    """A fake compute backend for the flow to submit through.

    Submission happens inside the flow (in the background), not on the
    route, so this patches ``compute_backend_for`` rather than the registry.
    A terminal status lets each submission return without entering the
    flow's monitor loop.
    """
    return install_fake_backend(
        monkeypatch,
        FakeComputeBackend(
            [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
        ),
    )


def _pin_and_clone(project_id: str, workflow_url: str) -> None:
    """Pin the project directly and drop a marker clone on disk.

    Only ``has_workflow``'s presence check needs satisfying here: these
    tests dispatch through a fake compute backend, which never touches
    the local tree.
    """
    with new_session() as session:
        project = session.get(Project, uuid.UUID(project_id))
        project.workflow_url = workflow_url
        project.workflow_sha = "a" * 40
        session.commit()
    mark_checkout(provisioned_dir(project_id))


def test_missing_project_id_is_422(app: FastAPI, db: Session) -> None:
    add_backend(app, db)
    res = TestClient(app).post("/runs/", json={})

    assert res.status_code == 422


def test_unpinned_project_without_a_workspace_is_409(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_backend(app, db)
    _terminal_backend(monkeypatch)
    client = TestClient(app)
    project_id = create_project(client)

    res = client.post("/runs/", json={"project_id": project_id})

    assert res.status_code == 409
    assert res.json()["code"] == ErrorCode.WORKFLOW_NOT_READY


def test_pinned_project_without_a_clone_on_disk_is_409(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_backend(app, db)
    _terminal_backend(monkeypatch)
    client = TestClient(app)
    project_id = create_project(client)
    with new_session() as session:
        project = session.get(Project, uuid.UUID(project_id))
        project.workflow_url = WORKFLOW
        session.commit()

    res = client.post("/runs/", json={"project_id": project_id})

    assert res.status_code == 409
    assert res.json()["code"] == ErrorCode.WORKFLOW_NOT_READY


def test_pinned_project_with_a_clone_dispatches_the_pinned_workflow(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_backend(app, db)
    fake = _terminal_backend(monkeypatch)
    client = TestClient(app)
    project_id = create_project(client)
    _pin_and_clone(project_id, WORKFLOW)

    res = client.post("/runs/", json={"project_id": project_id})

    assert res.status_code == 201, res.text
    # Submission happens inside the flow, in the background.
    wait_for_create_calls(fake, 1)
    spec = fake.created[0][1]
    assert spec.workdir_path == str(provisioned_dir(project_id))
    # A plain run joins the between-workflow cache; the old cache-key and
    # import fields are gone and have nothing to leak onto.
    assert spec.cache is True
    for gone in ("cache_key", "cache_dirs", "import_networks", "local_path"):
        assert not hasattr(spec, gone)


def test_a_body_still_carrying_workflow_or_git_ref_changes_nothing(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``workflow`` and ``git_ref`` are gone from ``RunCreate``: an older
    client's body still carrying them is ignored, and a pinned project
    dispatches its own pinned workflow regardless of what the body claims."""
    add_backend(app, db)
    fake = _terminal_backend(monkeypatch)
    client = TestClient(app)
    project_id = create_project(client)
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
    wait_for_create_calls(fake, 1)
    assert fake.created[0][1].workdir_path == str(provisioned_dir(project_id))


# --- full lifecycle, against the real run flow ---------------------------


@pytest.fixture
def local_app(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """A local-mode app whose runs execute the real run flow.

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


def _submit(client: TestClient, project_id: str) -> str:
    """Pin the project to a fresh local git remote and clone it into the
    workdir directly, standing in for the workspace endpoint these tests
    don't exercise, then submit."""
    with new_session() as db:
        project = db.get(Project, uuid.UUID(project_id))
        if project.workflow_url is None:
            origin = local_git_origin()
            clone = provisioned_dir(project_id)
            # The app dir already exists from project creation, so a raw
            # `git clone` would refuse it. Use the app's own clone helper.
            workdir_git.clone_repo(origin, clone)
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
    project_id = create_project_full(local_app)
    run_id = _submit(local_app, project_id)

    assert _poll(local_app, run_id, "COMPLETED") == "COMPLETED"
    detail = local_app.get(f"{API}/runs/{run_id}", headers=JSON).json()
    clone = provisioned_dir(project_id)
    head_sha = subprocess.run(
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
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second run genuinely queues behind the first's project lock and
    then completes, rather than crashing or being silently dropped.

    `_poll`'s budget is seconds, not `ACQUIRE_ATTEMPT_SECONDS`' real-world
    30s between retries (fine for a production queue, far too slow for the
    first's near-instant fake-pixi run to free the lock within this test),
    so this shrinks it the same way `test_run_limits.py` does for its own
    blocked-acquirer tests.
    """
    monkeypatch.setattr(limits_module, "ACQUIRE_ATTEMPT_SECONDS", 0.05)
    project_id = create_project_full(local_app)
    first = _submit(local_app, project_id)
    second = _submit(local_app, project_id)

    assert _poll(local_app, first, "COMPLETED") == "COMPLETED"
    assert _poll(local_app, second, "COMPLETED") == "COMPLETED"


def test_run_deletion_leaves_workdir_files_on_disk(local_app: TestClient) -> None:
    project_id = create_project_full(local_app)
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
    with new_session() as db:
        db.get(Project, uuid.UUID(project_id)).workflow_sha = "a" * 40
        db.commit()


def test_workdir_lists_and_downloads_files(local_app: TestClient) -> None:
    project_id = create_project_full(local_app)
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
    project_id = create_project_full(local_app)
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
    project_id = create_project_full(local_app)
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
    project_id = create_project_full(local_app)

    res = local_app.post(
        f"{API}/projects/{project_id}/workdir/files",
        headers=JSON,
        data={"path": "config.yaml"},
        files={"file": ("config.yaml", b"x", "text/plain")},
    )

    assert res.status_code == 409, res.text
    # An early write would leave a non-empty-of-content target the clone
    # refuses. The eagerly-created app dir is the only thing there.
    workdir = provisioned_dir(project_id)
    assert [p.name for p in workdir.iterdir()] == [".pypsa-app"]


def _add_live_run(project_id: str, status: RunStatus = RunStatus.QUEUED) -> uuid.UUID:
    """A bare run row on the project, standing in for one in flight."""
    run_id = uuid.uuid4()
    with new_session() as db:
        db.add(
            Run(
                id=run_id,
                project_id=uuid.UUID(project_id),
                workflow="x",
                status=status,
            )
        )
        db.commit()
    return run_id


def _set_status(run_id: uuid.UUID, status: RunStatus) -> None:
    with new_session() as db:
        db.get(Run, run_id).status = status
        db.commit()


def _upload(client: TestClient, project_id: str, path: str = "in.txt"):
    return client.post(
        f"{API}/projects/{project_id}/workdir/files",
        headers=JSON,
        data={"path": path},
        files={"file": ("f", b"x", "text/plain")},
    )


@pytest.mark.parametrize("status", [RunStatus.QUEUED, RunStatus.RUNNING])
def test_upload_is_refused_while_a_run_is_live(
    local_app: TestClient, status: RunStatus
) -> None:
    project_id = create_project_full(local_app)
    _materialize_workspace(project_id)
    run_id = _add_live_run(project_id, status)

    res = _upload(local_app, project_id)

    assert res.status_code == 409, res.text
    body = res.json()
    assert body["code"] == ErrorCode.RUN_IN_PROGRESS
    assert body["run_id"] == str(run_id)
    assert str(run_id) in body["detail"]
    assert status.value in body["detail"]
    assert not (provisioned_dir(project_id) / "in.txt").exists()


@pytest.mark.parametrize(
    "status", [RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CRASHED]
)
def test_upload_succeeds_once_the_run_is_terminal(
    local_app: TestClient, status: RunStatus
) -> None:
    project_id = create_project_full(local_app)
    _materialize_workspace(project_id)
    run_id = _add_live_run(project_id, RunStatus.RUNNING)
    assert _upload(local_app, project_id).status_code == 409

    _set_status(run_id, status)

    assert _upload(local_app, project_id).status_code == 201


def test_upload_succeeds_right_after_cancel(local_app: TestClient) -> None:
    project_id = create_project_full(local_app)
    _materialize_workspace(project_id)
    run_id = _add_live_run(project_id, RunStatus.RUNNING)
    with new_session() as db:
        control.cancel_run(db, db.get(Run, run_id))

    assert _upload(local_app, project_id).status_code == 201


def test_a_run_on_another_project_does_not_block_upload(
    local_app: TestClient,
) -> None:
    project_id = create_project_full(local_app)
    other_id = create_project_full(local_app)
    _materialize_workspace(project_id)
    _add_live_run(other_id, RunStatus.RUNNING)

    assert _upload(local_app, project_id).status_code == 201


def test_promote_is_refused_while_a_run_is_live(
    local_app: TestClient, nc_file: Path
) -> None:
    project_id = create_project_full(local_app)
    _write_workdir_file(project_id, "results/net.nc", nc_file.read_bytes())
    run_id = _add_live_run(project_id, RunStatus.RUNNING)

    res = local_app.post(
        f"{API}/projects/{project_id}/promote",
        headers=JSON,
        json={"path": "results/net.nc"},
    )

    assert res.status_code == 409, res.text
    assert res.json()["code"] == ErrorCode.RUN_IN_PROGRESS
    assert res.json()["run_id"] == str(run_id)


def test_listing_and_reads_work_while_a_run_is_live(local_app: TestClient) -> None:
    project_id = create_project_full(local_app)
    _write_workdir_file(project_id, "results/output.csv", b"a,b\n")
    _add_live_run(project_id, RunStatus.RUNNING)

    listing = local_app.get(f"{API}/projects/{project_id}/workdir", headers=JSON)
    assert listing.status_code == 200
    dl = local_app.get(
        f"{API}/projects/{project_id}/workdir/results/output.csv", headers=JSON
    )
    assert dl.status_code == 200
    assert dl.content == b"a,b\n"


def test_traversal_rejected_on_read_and_write(local_app: TestClient) -> None:
    project_id = create_project_full(local_app)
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
    project_id = create_project_full(local_app)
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
    project_id = create_project_full(local_app)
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
    project_id = create_project_full(local_app)
    _write_workdir_file(project_id, "results/output.csv", b"x")
    res = local_app.post(
        f"{API}/projects/{project_id}/promote",
        headers=JSON,
        json={"path": "results/output.csv"},
    )
    assert res.status_code == 422


def test_promote_with_foreign_run_is_422(local_app: TestClient, nc_file: Path) -> None:
    project_id = create_project_full(local_app)
    other_id = create_project_full(local_app)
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
    project_id = create_project_full(local_app)
    run_id = _submit(local_app, project_id)
    _poll(local_app, run_id, "COMPLETED")
    _write_workdir_file(project_id, "results/output.csv", b"data")

    dl = local_app.get(f"{API}/runs/{run_id}/outputs/results/output.csv", headers=JSON)
    assert dl.status_code == 200
    assert dl.content == b"data"
