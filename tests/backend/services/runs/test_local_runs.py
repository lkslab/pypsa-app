"""How a run executes in local mode, end to end through the real seam.

`ComputeAdapter` wraps a genuine `ShellBackend` over `ProcessTransport`, a real
detached subprocess with only `pixi` faked (`tests/support/pixi.py`'s
`write_fake_pixi`). `POST /runs/` inserts the run and its job, and `drain_jobs` executes
the job in-process the way the worker child does. Scripted cases (retries, transient
errors, forced terminals) live in `tests/worker/jobs/run/` against a
`FakeComputeBackend`.
"""

from __future__ import annotations

import os
import subprocess
import threading
import uuid
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import object_session

from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Project,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.services.runs.compute.adapter import ComputeAdapter
from pypsa_app.backend.services.runs.record import job_rows
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.backend.settings import install_overrides
from pypsa_app.backend.workdir.paths import project_dir, store_dir
from runner.sitetier import (
    objects_path,
    output_cache_url,
    storage_prefix_path,
    tier_root,
)
from tests.support.events import TS, job_finished, job_info, job_started
from tests.support.git import git
from tests.support.jobs import drain_jobs
from tests.support.pixi import write_fake_pixi
from tests.support.procs import wait_dead, wait_for_pid

if TYPE_CHECKING:
    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session

API = "/runs"
JSON = {"Accept": "application/json"}


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((runs_router, "/runs"),)


@pytest.fixture
def origin_repo(tmp_path: Path) -> Path:
    """A git remote with one commit, clonable by local path."""
    repo = tmp_path / "origin"
    repo.mkdir()
    git("init", "-b", "main", cwd=repo)
    git("config", "user.email", "t@example.invalid", cwd=repo)
    git("config", "user.name", "t", cwd=repo)
    (repo / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    (repo / "pixi.lock").write_text("version: 6\n")
    git("add", "-A", cwd=repo)
    git("commit", "-m", "init", cwd=repo)
    return repo


def _head_sha(repo: Path) -> str:
    return git("rev-parse", "HEAD", cwd=repo)


def _project(db: Session, **kwargs: object) -> Project:
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}", **kwargs)
    db.add(project)
    db.commit()
    return project


def _materialize_clone(project: Project, origin: Path) -> None:
    """Clone ``origin`` into the project's workdir, standing in for the
    workflow-clone step a real run now requires before submission."""
    workdir = project_dir(project)
    workdir.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "clone", str(origin), str(workdir)], check=True, capture_output=True
    )
    project.workflow_sha = _head_sha(origin)
    object_session(project).commit()


def add_local_backend(app: FastAPI, db: Session) -> ComputeBackendRow:
    existing = db.scalar(
        select(ComputeBackendRow).where(ComputeBackendRow.type == BackendType.LOCAL)
    )
    if existing:
        return existing
    backend = ComputeBackendRow(name="local", type=BackendType.LOCAL, is_active=True)
    db.add(backend)
    db.commit()
    return backend


@pytest.fixture
def pixi_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A directory on PATH, ready for a fake ``pixi`` executable to land in."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return bindir


def _settled_row(run_id: uuid.UUID) -> Run:
    """Execute the queued run job, then read the settled row."""
    drain_jobs(kinds=("run",))
    return _terminal_row(run_id)


def _terminal_row(run_id: uuid.UUID) -> Run:
    with new_session() as session:
        row = session.get(Run, run_id)
        assert row is not None
        assert row.status in TERMINAL_STATUSES, f"run {run_id} never settled"
        session.expunge(row)
        return row


def test_local_run_completes_end_to_end_through_the_api(
    app: FastAPI,
    db: Session,
    origin_repo: Path,
    pixi_bin: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real detached subprocess (only ``pixi`` faked) completes through the
    route: the app-side console log holds its lines, and its events land as
    ``run_jobs`` rows. The pull-back runs while the row is still RUNNING."""
    seen_at_collect: list[RunStatus] = []
    real_collect = ComputeAdapter.collect

    async def _spy_collect(self: ComputeAdapter, job_id: str, *args: object) -> object:
        with new_session() as peek:
            seen_at_collect.append(peek.get(Run, uuid.UUID(job_id)).status)
        return await real_collect(self, job_id, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(ComputeAdapter, "collect", _spy_collect)
    write_fake_pixi(
        pixi_bin,
        lines=["snakemake starting", "snakemake done"],
        events=[
            job_info(1, "all"),
            job_started(1),
            job_finished(1, ts=TS + timedelta(seconds=1)),
        ],
    )
    project = _project(db, workflow_url=str(origin_repo))
    _materialize_clone(project, origin_repo)
    add_local_backend(app, db)
    client = TestClient(app)

    res = client.post(f"{API}/", headers=JSON, json={"project_id": str(project.id)})
    assert res.status_code == 201, res.text
    run_id = uuid.UUID(res.json()["id"])

    row = _settled_row(run_id)
    assert seen_at_collect == [RunStatus.RUNNING]
    assert row.status is RunStatus.COMPLETED
    assert row.exit_code == 0
    assert row.git_sha == _head_sha(origin_repo)
    assert row.git_dirty is False

    log_text = storage.read_console_tail(run_id, 1 << 20)
    assert "snakemake starting" in log_text
    assert "snakemake done" in log_text

    with new_session() as db2:
        jobs = job_rows(db2, run_id)
    assert len(jobs) == 1
    assert jobs[0].rule == "all"
    assert jobs[0].status.value == "COMPLETED"


def test_local_run_env_drops_settings_secrets_and_keeps_proxies(
    app: FastAPI,
    db: Session,
    origin_repo: Path,
    pixi_bin: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The run `from_settings` builds filters its subprocess env at the seam."""
    monkeypatch.setenv("AGENT_LLM_API_KEY", "leak-me")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    argv_log = tmp_path / "argv.log"
    write_fake_pixi(
        pixi_bin, argv_log=argv_log, echo_env=["AGENT_LLM_API_KEY", "HTTPS_PROXY"]
    )
    project = _project(db, workflow_url=str(origin_repo))
    _materialize_clone(project, origin_repo)
    add_local_backend(app, db)
    client = TestClient(app)

    res = client.post(f"{API}/", headers=JSON, json={"project_id": str(project.id)})
    assert res.status_code == 201, res.text

    row = _settled_row(uuid.UUID(res.json()["id"]))
    assert row.status is RunStatus.COMPLETED
    lines = argv_log.read_text().splitlines()
    assert "AGENT_LLM_API_KEY=" in lines
    assert "AGENT_LLM_API_KEY=leak-me" not in lines
    assert "HTTPS_PROXY=http://proxy.example:3128" in lines


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_local_run_gets_cache_flags_and_env_before_configfile(
    app: FastAPI,
    db: Session,
    origin_repo: Path,
    pixi_bin: Path,
    tmp_path: Path,
) -> None:
    """``from_settings`` hands runner the app-wide cache dir, so a local
    run's snakemake invocation carries the between-workflow cache flags."""
    argv_log = tmp_path / "argv.log"
    write_fake_pixi(pixi_bin, argv_log=argv_log)
    project = _project(db, workflow_url=str(origin_repo))
    _materialize_clone(project, origin_repo)
    configfile = project_dir(project) / "config" / "test.yaml"
    configfile.parent.mkdir()
    configfile.write_text("x: 1\n")
    add_local_backend(app, db)
    client = TestClient(app)

    res = client.post(
        f"{API}/",
        headers=JSON,
        json={"project_id": str(project.id), "configfile": "config/test.yaml"},
    )
    assert res.status_code == 201, res.text

    row = _settled_row(uuid.UUID(res.json()["id"]))
    assert row.status is RunStatus.COMPLETED

    argv = argv_log.read_text().splitlines()
    site_tier = tier_root(str(store_dir()))
    job_id = res.json()["id"]
    # The wrapper's own `--unlock` invocation runs first and logs its own
    # argv (just `--unlock --configfile ...`, no cache flags), so the main
    # invocation's `--configfile` is only ever found from `cache_index` on.
    cache_index = argv.index("--cache")
    assert argv[cache_index : cache_index + 3] == [
        "--cache",
        "--local-storage-prefix",
        storage_prefix_path(site_tier, job_id),
    ]
    assert cache_index < argv.index("--configfile", cache_index)
    assert argv[-1] == f"SNAKEMAKE_OUTPUT_CACHE={output_cache_url('')}"
    assert Path(objects_path(site_tier)).is_dir()
    # The wrapper removes its own per-job storage subdirectory once the run
    # exits, so only the shared parent survives.
    assert not Path(storage_prefix_path(site_tier, job_id)).exists()


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_registered_project_run_shares_the_app_wide_cache(
    db: Session,
    app: FastAPI,
    origin_repo: Path,
    pixi_bin: Path,
    tmp_path: Path,
) -> None:
    """The cache is runner-wide, so a registered directory's run gets the
    same cache flags as a provisioned project's (the per-run in-place opt-out
    did not survive the move to the ``ComputeBackend`` seam)."""
    argv_log = tmp_path / "argv.log"
    write_fake_pixi(pixi_bin, argv_log=argv_log)
    project = _project(db, path=str(origin_repo))
    add_local_backend(app, db)
    client = TestClient(app)

    res = client.post(f"{API}/", headers=JSON, json={"project_id": str(project.id)})
    assert res.status_code == 201, res.text

    row = _settled_row(uuid.UUID(res.json()["id"]))
    assert row.status is RunStatus.COMPLETED

    argv = argv_log.read_text().splitlines()
    assert "--cache" in argv
    assert argv[-1] == f"SNAKEMAKE_OUTPUT_CACHE={output_cache_url('')}"


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_local_run_with_an_upstream_gets_its_host_and_no_token(
    app: FastAPI,
    db: Session,
    origin_repo: Path,
    pixi_bin: Path,
    tmp_path: Path,
) -> None:
    install_overrides(upstream_url="https://hosted.example:8443/x")
    argv_log = tmp_path / "argv.log"
    write_fake_pixi(pixi_bin, argv_log=argv_log)
    project = _project(db, path=str(origin_repo))
    add_local_backend(app, db)
    client = TestClient(app)

    res = client.post(f"{API}/", headers=JSON, json={"project_id": str(project.id)})
    assert res.status_code == 201, res.text

    row = _settled_row(uuid.UUID(res.json()["id"]))
    assert row.status is RunStatus.COMPLETED
    assert row.store_token_hash is None
    argv = argv_log.read_text().splitlines()
    assert argv[-1] == "SNAKEMAKE_OUTPUT_CACHE=pypsa-app://hosted.example:8443"
    token_file = Path(origin_repo) / ".pypsa-app" / "runs" / res.json()["id"]
    assert not (token_file / "store-token").exists()


def test_cancel_kills_the_process_group_and_settles_the_run(
    app: FastAPI,
    db: Session,
    origin_repo: Path,
    pixi_bin: Path,
) -> None:
    """The run job executes on a thread against a genuine subprocess while the cancel
    route settles the row and stops the process group.
    """
    write_fake_pixi(pixi_bin, sleep=300)
    project = _project(db, workflow_url=str(origin_repo))
    _materialize_clone(project, origin_repo)
    add_local_backend(app, db)
    client = TestClient(app)
    res = client.post(f"{API}/", headers=JSON, json={"project_id": str(project.id)})
    assert res.status_code == 201, res.text
    run_id = uuid.UUID(res.json()["id"])

    worker = threading.Thread(target=drain_jobs, kwargs={"kinds": ("run",)})
    worker.start()
    try:
        pid = wait_for_pid(project_dir(project), run_id)

        cancel = client.post(f"{API}/{run_id}/cancel")
        assert cancel.status_code == 200, cancel.text

        wait_dead(pid)
    finally:
        worker.join(timeout=60)
    assert not worker.is_alive()
    assert _terminal_row(run_id).status is RunStatus.CANCELLED


def test_registered_project_runs_in_place_and_leaves_workflow_sha_untouched(
    app: FastAPI,
    db: Session,
    origin_repo: Path,
    pixi_bin: Path,
) -> None:
    """HEAD moves with the user's own commits, but the registration pin
    (``workflow_sha``) never does."""
    write_fake_pixi(pixi_bin)
    project = _project(db, path=str(origin_repo), workflow_sha="pinned")
    add_local_backend(app, db)
    client = TestClient(app)

    res = client.post(f"{API}/", headers=JSON, json={"project_id": str(project.id)})
    assert res.status_code == 201, res.text
    run_id = uuid.UUID(res.json()["id"])

    row = _settled_row(run_id)
    assert row.status is RunStatus.COMPLETED
    assert row.git_sha == _head_sha(origin_repo)
    with new_session() as db2:
        assert db2.get(Project, project.id).workflow_sha == "pinned"
