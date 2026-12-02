"""Project-required run creation and keyed dispatch, end to end.

The pinning and payload rules run against a fake compute backend. The full
lifecycle runs the real run body against a throwaway local git remote, with
only pixi faked (a trivial always-succeeds shim on PATH) so no real snakemake
executes.
"""

from __future__ import annotations

import asyncio
import io
import os
import subprocess
import uuid
import zipfile
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ErrorCode, ForbiddenError, UnprocessableError
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    FileFill,
    Project,
    ProjectRole,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.projects import files
from pypsa_app.backend.services.projects.workdir import (
    read_workdir_file,
    workdir_download,
    write_workdir_file,
)
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.services.runs.live import RunInProgressError
from pypsa_app.backend.workdir import git as workdir_git
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.worker.jobs import run as run_job
from runner.models import JobStatusResponse
from tests.support.fakes.compute import (
    FakeComputeBackend,
    install_fake_backend,
)
from tests.support.flows import create_project, create_project_full, local_git_origin
from tests.support.git import mark_checkout
from tests.support.jobs import drain_jobs
from tests.support.settings import settings_override
from tests.support.users import editor_access
from tests.support.workdir import add_live_run, poll_run_status
from tests.support.worker import IdleWorker

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session


def provisioned_dir(project_id) -> Path:
    """The workdir of a provisioned project, for a test holding only its id."""
    return project_dir(Project(id=uuid.UUID(str(project_id)), name="p"))


API = "/api/v1"
JSON = {"Accept": "application/json"}
WORKFLOW = "https://github.com/PyPSA/pypsa-eur"
OTHER_WORKFLOW = "https://github.com/PyPSA/pypsa-earth"


# --- pinning and payload, against a fake compute backend -----------------


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return (
        (runs_router, "/runs"),
        (projects_router, "/projects"),
    )


def add_backend(app: FastAPI, db: Session) -> ComputeBackendRow:
    b = ComputeBackendRow(name="local", type=BackendType.LOCAL)
    db.add(b)
    db.commit()
    return b


def _terminal_backend(monkeypatch: pytest.MonkeyPatch) -> FakeComputeBackend:
    """A fake compute backend for the run job to submit through.

    A terminal status lets each submission return without entering the monitor loop.
    """
    return install_fake_backend(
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
    # Submission happens when a worker executes the run job.
    assert drain_jobs(kinds=("run",)) == 1
    assert len(fake.created) == 1
    spec = fake.created[0][1]
    assert spec.workdir_path == str(provisioned_dir(project_id))
    # JobCreate has no cache/import fields for them to leak onto.
    for gone in ("cache", "cache_key", "cache_dirs", "import_networks", "local_path"):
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
    assert drain_jobs(kinds=("run",)) == 1
    assert fake.created[0][1].workdir_path == str(provisioned_dir(project_id))


# --- full lifecycle, against the real run body ---------------------------


@pytest.fixture
def local_app(tmp_path, nc_file, monkeypatch: pytest.MonkeyPatch):
    """A local-mode app whose runs execute the real run body.

    A trivial always-succeeds pixi shim goes on PATH and leaves a network file behind in
    the workdir, like a workflow.
    """
    bindir = tmp_path / "bin"
    bindir.mkdir()
    shim = bindir / "pixi"
    shim.write_text(
        # The pause keeps the file's mtime after the run's `started_at`, which
        # is stamped once `create` returns, so the record credits the run.
        '#!/bin/bash\n[ "$1" = "install" ] && exit 0\n'
        "sleep 0.5\nmkdir -p results/networks\n"
        f"cp '{nc_file}' results/networks/solved.nc\n"
    )
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")

    settings_override(mode="local", data_dir=str(tmp_path))
    with TestClient(create_app(worker_factory=IdleWorker)) as client:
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


def test_run_completes_and_records_git_state(local_app: TestClient) -> None:
    project_id = create_project_full(local_app)
    run_id = _submit(local_app, project_id)

    assert poll_run_status(local_app, run_id, "COMPLETED") == "COMPLETED"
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


def test_a_settled_run_already_holds_its_networks(local_app: TestClient) -> None:
    project_id = create_project_full(local_app)
    run_id = _submit(local_app, project_id)

    poll_run_status(local_app, run_id, "COMPLETED")

    record = provisioned_dir(project_id) / "results" / "networks" / "solved.record"
    assert record.is_dir()
    listing = local_app.get(f"{API}/projects/{project_id}/networks", headers=JSON)
    entry = {e["path"]: e for e in listing.json()["data"]}[
        "results/networks/solved.record"
    ]
    assert entry["state"] == "ready"
    assert entry["run_id"] == run_id


def test_a_failing_conversion_never_fails_the_run(
    local_app: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: object, **_kwargs: object) -> None:
        msg = "conversion exploded"
        raise RuntimeError(msg)

    monkeypatch.setattr(run_job, "reconcile", boom)
    project_id = create_project_full(local_app)
    run_id = _submit(local_app, project_id)

    assert poll_run_status(local_app, run_id, "COMPLETED") == "COMPLETED"


def test_second_run_on_the_same_project_completes_after_the_first(
    local_app: TestClient,
) -> None:
    project_id = create_project_full(local_app)
    first = _submit(local_app, project_id)
    second = _submit(local_app, project_id)

    assert poll_run_status(local_app, first, "COMPLETED") == "COMPLETED"
    assert poll_run_status(local_app, second, "COMPLETED") == "COMPLETED"


def test_run_deletion_leaves_workdir_files_on_disk(local_app: TestClient) -> None:
    project_id = create_project_full(local_app)
    run_id = _submit(local_app, project_id)
    poll_run_status(local_app, run_id, "COMPLETED")

    # A file the run would have produced in the shared workdir.
    sentinel = provisioned_dir(project_id) / "results" / "out.csv"
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    sentinel.write_text("kept")

    res = local_app.delete(f"{API}/runs/{run_id}", headers=JSON)
    assert res.status_code == 200

    assert sentinel.read_text() == "kept"


# --- browse, download, upload over HTTP --------------------------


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


PNG = b"\x89PNG\r\n\x1a\nfake"


def test_workdir_image_is_served_inline(local_app: TestClient) -> None:
    project_id = create_project_full(local_app)
    _write_workdir_file(project_id, "figures/plot.png", PNG)

    res = local_app.get(f"{API}/projects/{project_id}/workdir/figures/plot.png")

    assert res.status_code == 200, res.text
    assert res.content == PNG
    assert res.headers["content-type"] == "image/png"
    assert res.headers["content-disposition"] == "inline; filename*=UTF-8''plot.png"
    assert res.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize("name", ["figures/plot.svg", "results/output.csv"])
def test_non_raster_workdir_files_stay_attachments(
    local_app: TestClient, name: str
) -> None:
    project_id = create_project_full(local_app)
    _write_workdir_file(project_id, name, b"<svg><script>x</script></svg>")

    res = local_app.get(f"{API}/projects/{project_id}/workdir/{name}")

    assert res.status_code == 200, res.text
    assert res.headers["content-type"] == "application/octet-stream"
    assert res.headers["content-disposition"].startswith("attachment;")


def test_missing_workdir_image_is_a_404(local_app: TestClient) -> None:
    project_id = create_project_full(local_app)
    _materialize_workspace(project_id)

    res = local_app.get(
        f"{API}/projects/{project_id}/workdir/figures/gone.png", headers=JSON
    )

    assert res.status_code == 404


def test_image_traversal_is_refused(local_app: TestClient) -> None:
    project_id = create_project_full(local_app)
    _materialize_workspace(project_id)

    res = local_app.get(
        f"{API}/projects/{project_id}/workdir/%2e%2e%2f%2e%2e%2fsecret.png",
        headers=JSON,
    )

    assert res.status_code == 403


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
        "state": "present",
        "source": None,
        "bytes_done": None,
        "bytes_total": None,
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
        "state": "present",
        "source": None,
        "bytes_done": None,
        "bytes_total": None,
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
    assert "code" not in body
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
        run = db.get(Run, run_id)
        control.cancel_run(db, editor_access(run.project), run)

    assert _upload(local_app, project_id).status_code == 201


def test_a_run_on_another_project_does_not_block_upload(
    local_app: TestClient,
) -> None:
    project_id = create_project_full(local_app)
    other_id = create_project_full(local_app)
    _materialize_workspace(project_id)
    _add_live_run(other_id, RunStatus.RUNNING)

    assert _upload(local_app, project_id).status_code == 201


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


def test_run_output_download_serves_a_workdir_file(local_app: TestClient) -> None:
    project_id = create_project_full(local_app)
    run_id = _submit(local_app, project_id)
    poll_run_status(local_app, run_id, "COMPLETED")
    _write_workdir_file(project_id, "results/output.csv", b"data")

    dl = local_app.get(f"{API}/runs/{run_id}/outputs/results/output.csv", headers=JSON)
    assert dl.status_code == 200
    assert dl.content == b"data"


def test_write_workdir_file_writes_under_the_editor_gate(store_env) -> None:
    db, _user, project = store_env
    root = project_dir(project)

    entry = write_workdir_file(db, editor_access(project), "a/b.txt", "hello")

    assert entry.path == "a/b.txt"
    assert (root / "a" / "b.txt").read_text() == "hello"
    assert read_workdir_file(project, "a/b.txt", 2) == b"he"


def test_write_workdir_file_is_refused_for_a_viewer(store_env) -> None:
    db, _user, project = store_env

    with pytest.raises(ForbiddenError):
        write_workdir_file(
            db, editor_access(project, role=ProjectRole.VIEWER), "a.txt", "x"
        )


def test_write_workdir_file_is_refused_under_a_live_run(store_env) -> None:
    db, _user, project = store_env
    root = project_dir(project)
    run = add_live_run(db, project, RunStatus.RUNNING)

    with pytest.raises(RunInProgressError) as refused:
        write_workdir_file(db, editor_access(project), "a.txt", "x")

    assert refused.value.run_id == run.id
    assert not (root / "a.txt").exists()


def _index_remote(remote: dict[str, bytes]) -> FakeComputeBackend:
    """Give the one project a cluster backend whose mirror holds `remote`."""
    with new_session() as db:
        project = db.scalars(select(Project)).one()
        db.add(ComputeBackendRow(name="slurm", type=BackendType.SLURM_SSH))
        db.commit()
        fake = install_fake_backend(
            FakeComputeBackend(shares_storage=False, remote_files=remote)
        )
        asyncio.run(files.refresh(db, project, "slurm"))
    return fake


def test_listing_shows_a_remote_file_with_size_and_source(
    local_app: TestClient,
) -> None:
    project_id = create_project_full(local_app)
    _index_remote({"results/big.nc": b"x" * 7})

    listing = local_app.get(
        f"{API}/projects/{project_id}/workdir",
        params={"path": "results"},
        headers=JSON,
    )

    assert listing.status_code == 200, listing.text
    assert listing.json()["entries"] == [
        {
            "name": "big.nc",
            "path": "results/big.nc",
            "kind": "file",
            "size": 7,
            "state": "remote",
            "source": "slurm",
            "bytes_done": None,
            "bytes_total": None,
        }
    ]


def test_download_fetches_a_small_remote_file_and_serves_its_bytes(
    local_app: TestClient,
) -> None:
    project_id = create_project_full(local_app)
    _index_remote({"results/small.csv": b"a,b\n1,2\n"})

    dl = local_app.get(
        f"{API}/projects/{project_id}/workdir/results/small.csv", headers=JSON
    )

    assert dl.status_code == 200, dl.text
    assert dl.content == b"a,b\n1,2\n"


def test_download_of_a_remote_only_directory_fetches_it_into_a_zip(
    local_app: TestClient,
) -> None:
    project_id = create_project_full(local_app)
    _index_remote({"results/a.csv": b"a", "results/b.csv": b"b"})

    dl = local_app.get(f"{API}/projects/{project_id}/workdir/results", headers=JSON)

    assert dl.status_code == 200, dl.text
    with zipfile.ZipFile(io.BytesIO(dl.content)) as zf:
        assert {n: zf.read(n) for n in zf.namelist()} == {
            "a.csv": b"a",
            "b.csv": b"b",
        }


def test_run_output_route_on_a_remote_only_directory_is_404_and_fetches_nothing(
    local_app: TestClient,
) -> None:
    project_id = create_project_full(local_app)
    run_id = _submit(local_app, project_id)
    poll_run_status(local_app, run_id, "COMPLETED")
    fake = _index_remote({"results/a.csv": b"a", "results/b.csv": b"b"})

    resp = local_app.get(f"{API}/runs/{run_id}/outputs/results", headers=JSON)

    assert resp.status_code == 404, resp.text
    assert fake.fetched == []
    with new_session() as db:
        assert db.scalars(select(FileFill)).all() == []


@pytest.mark.parametrize("path", ["", "."])
def test_download_of_the_workdir_root_is_refused(store_env, path: str) -> None:
    db, _user, project = store_env

    with pytest.raises(UnprocessableError):
        asyncio.run(workdir_download(db, project, path))
