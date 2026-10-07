"""How a run executes in local mode, end to end through the real seam.

`LocalComputeBackend` (`services/runs/compute/local.py`) wraps a genuine
`ShellBackend` over `ProcessTransport`: a real detached subprocess, a real
process group, real control-directory files, with only `pixi` faked
(`tests/runner/fakes.py`'s `write_fake_pixi`) so no real snakemake
executes. Driven through `POST /runs/` on the local sentinel backend, the
eager seam runs the dispatched flow for real but in-thread, which covers
create, console/job output, and the terminal snapshot fast; cancelling a live
subprocess needs the one thing the eager seam cannot give it (a real
subprocess Prefect can signal through its own worker), so that lands in the
single test marked `prefect_serve`, which drives the real local run
deployment end to end. Everything scripted (retries, transient errors,
forced terminals) lives in `test_run_flow.py` against a `FakeComputeBackend`
instead.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from prefect.client.orchestration import get_client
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
from pypsa_app.backend.services.projects.workdir import project_dir, snakemake_cache_dir
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.services.runs.compute.local import LocalComputeBackend
from pypsa_app.backend.services.runs.record import job_rows
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.backend.settings import settings
from runner import control
from runner.caching import output_cache_path, storage_prefix_path
from tests.helpers.git import git
from tests.helpers.waiting import wait_for
from tests.runner.fakes import write_fake_pixi

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.prefect

API = "/runs"
JSON = {"Accept": "application/json"}


@pytest.fixture
def app(app_factory) -> FastAPI:
    """A migrated database plus the admin user, with data_dir under tmp_path."""
    return app_factory((runs_router, "/runs"))


@pytest.fixture
def origin_repo(tmp_path: Path) -> Path:
    """A git remote with one commit, clonable by local path."""
    repo = tmp_path / "origin"
    repo.mkdir()
    git("init", "-b", "main", cwd=repo)
    git("config", "user.email", "t@example.invalid", cwd=repo)
    git("config", "user.name", "t", cwd=repo)
    (repo / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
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
    app.state.backend_registry.register(backend)
    return backend


@pytest.fixture
def pixi_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A directory on PATH, ready for a fake ``pixi`` executable to land in."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return bindir


def _wait_for_terminal_row(run_id: uuid.UUID, timeout: float = 30.0) -> Run:
    """The run's row once it is terminal and its flow run has finished.

    A terminal row alone is no sync point: a job that exits before `create()`
    returns is settled by `launch` itself, ahead of `monitor`'s first drain of
    the console and events streams. The flow run (whose id is the run id) only
    goes final after `monitor` and `finalize` return.
    """

    def _check() -> Run | None:
        with new_session() as session:
            row = session.get(Run, run_id)
        if row is None or row.status not in TERMINAL_STATUSES:
            return None
        with get_client(sync_client=True) as client:
            state = client.read_flow_run(run_id).state
        return row if state is not None and state.is_final() else None

    return wait_for(
        _check, timeout=timeout, message=f"run {run_id} never reached a terminal status"
    )


def _wait_dead(pid: int, timeout: float = 10.0) -> bool:
    def _check() -> bool | None:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return None

    return wait_for(
        _check, timeout=timeout, message=f"process {pid} outlived cancellation"
    )


def _wait_for_pid(workdir: Path, run_id: uuid.UUID, timeout: float = 30.0) -> int:
    """Read runner's own control-directory pid file for this job."""
    pid_path = control.control_file(str(workdir), str(run_id), control.PID_FILE)

    def _check() -> int | None:
        path = Path(pid_path)
        if not path.is_file():
            return None
        text = path.read_text().strip()
        return int(text) if text else None

    return wait_for(_check, timeout=timeout, message=f"{pid_path} was never written")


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
    real_collect = LocalComputeBackend.collect

    def _spy_collect(self: LocalComputeBackend, job_id: str, *args: object) -> object:
        with new_session() as peek:
            seen_at_collect.append(peek.get(Run, uuid.UUID(job_id)).status)
        return real_collect(self, job_id, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(LocalComputeBackend, "collect", _spy_collect)
    write_fake_pixi(
        pixi_bin,
        lines=["snakemake starting", "snakemake done"],
        events_lines=[
            '{"event": "job_info", "jobid": 1, "rule": "all"}',
            '{"event": "job_started", "jobs": [1], "ts": "2025-01-01T10:00:00+00:00"}',
            '{"event": "job_finished", "jobid": 1, "ts": "2025-01-01T10:00:01+00:00"}',
        ],
    )
    project = _project(db, workflow_url=str(origin_repo))
    _materialize_clone(project, origin_repo)
    add_local_backend(app, db)
    client = TestClient(app)

    res = client.post(f"{API}/", headers=JSON, json={"project_id": str(project.id)})
    assert res.status_code == 201, res.text
    run_id = uuid.UUID(res.json()["id"])

    row = _wait_for_terminal_row(run_id)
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

    row = _wait_for_terminal_row(uuid.UUID(res.json()["id"]))
    assert row.status is RunStatus.COMPLETED

    argv = argv_log.read_text().splitlines()
    cache_dir = str(snakemake_cache_dir())
    job_id = res.json()["id"]
    # The wrapper's own `--unlock` invocation runs first and logs its own
    # argv (just `--unlock --configfile ...`, no cache flags), so the main
    # invocation's `--configfile` is only ever found from `cache_index` on.
    cache_index = argv.index("--cache")
    assert argv[cache_index : cache_index + 3] == [
        "--cache",
        "--local-storage-prefix",
        storage_prefix_path(cache_dir, job_id),
    ]
    assert cache_index < argv.index("--configfile", cache_index)
    assert argv[-1] == f"SNAKEMAKE_OUTPUT_CACHE={output_cache_path(cache_dir)}"
    assert Path(output_cache_path(cache_dir)).is_dir()
    # The wrapper removes its own per-job storage subdirectory once the run
    # exits, so only the shared parent survives.
    assert not Path(storage_prefix_path(cache_dir, job_id)).exists()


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

    row = _wait_for_terminal_row(uuid.UUID(res.json()["id"]))
    assert row.status is RunStatus.COMPLETED

    argv = argv_log.read_text().splitlines()
    assert "--cache" in argv
    cache_dir = str(snakemake_cache_dir())
    assert argv[-1] == f"SNAKEMAKE_OUTPUT_CACHE={output_cache_path(cache_dir)}"


def _wait_for_deployment(name: str, timeout: float = 60) -> None:
    """Block until the serve loop has registered ``name`` with the API."""
    from prefect.client.orchestration import get_client

    async def _exists() -> bool:
        async with get_client() as client:
            try:
                await client.read_deployment_by_name(name)
            except Exception:  # noqa: BLE001 probe, any failure means "not yet"
                return False
            return True

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if asyncio.run(_exists()):
            return
        time.sleep(0.5)
    raise AssertionError(f"deployment {name} never registered")


@pytest.mark.prefect_serve
def test_cancel_through_the_real_serve_loop_kills_the_process_group(
    app: FastAPI,
    db: Session,
    origin_repo: Path,
    pixi_bin: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real path: a serve-loop deployment worker runs the flow as a
    genuine subprocess, so cancelling it exercises Prefect's own cancellation
    manager (real signal delivery) rather than the eager seam's in-thread
    call, which nothing outside the process could ever signal.
    """
    from prefect.settings import PREFECT_SERVER_DATABASE_CONNECTION_URL

    from pypsa_app.backend.tasks.run_flow import RUN_FLOW_NAME
    from pypsa_app.backend.tasks.serving import RUN_DEPLOYMENT_NAME, LocalPrefect

    # The flow subprocess builds its own app Settings() straight from the
    # environment, not from this process's monkeypatched settings object.
    monkeypatch.setenv("DATA_DIR", settings.data_dir)
    monkeypatch.setenv(
        "PREFECT_SERVER_DATABASE_CONNECTION_URL",
        PREFECT_SERVER_DATABASE_CONNECTION_URL.value(),
    )
    write_fake_pixi(pixi_bin, sleep=300)
    project = _project(db, workflow_url=str(origin_repo))
    _materialize_clone(project, origin_repo)
    add_local_backend(app, db)

    LocalPrefect().start()
    _wait_for_deployment(f"{RUN_FLOW_NAME}/{RUN_DEPLOYMENT_NAME}")

    client = TestClient(app)
    res = client.post(f"{API}/", headers=JSON, json={"project_id": str(project.id)})
    assert res.status_code == 201, res.text
    run_id = uuid.UUID(res.json()["id"])

    pid = _wait_for_pid(project_dir(project), run_id)

    cancel = client.post(f"{API}/{run_id}/cancel")
    assert cancel.status_code == 200, cancel.text

    assert _wait_dead(pid), "the workflow's process group outlived cancellation"
    row = _wait_for_terminal_row(run_id)
    assert row.status is RunStatus.CANCELLED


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

    row = _wait_for_terminal_row(run_id)
    assert row.status is RunStatus.COMPLETED
    assert row.git_sha == _head_sha(origin_repo)
    with new_session() as db2:
        assert db2.get(Project, project.id).workflow_sha == "pinned"
