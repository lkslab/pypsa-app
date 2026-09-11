"""How a run executes in local mode.

Two layers, both real. The lower layer drives the Prefect flow directly
(``run_local.py``) under the session's Prefect harness, against a real
(local-path) git remote and a fake ``pixi`` on PATH: workdir preparation,
subprocess handling, and row bookkeeping are all genuine, with only snakemake
itself faked. The upper layer is the path a user actually takes, through
``/runs``: the eager seam runs the same flow for real but in-thread, which
covers create, live logs, and the terminal snapshot fast; cancelling a live
subprocess needs the one thing the eager seam cannot give it (a real
subprocess Prefect can signal), so that lands in the single test marked
``prefect_serve``, which drives the real local run deployment end to end.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import signal as signal_module
import subprocess
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from prefect.exceptions import TerminationSignal
from sqlalchemy import select

from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Project,
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
)
from pypsa_app.backend.services.backend_registry import LOCAL_BACKEND_URL
from pypsa_app.backend.services.project_workdir import (
    project_dir,
    snakemake_cache_dir,
    snkmt_db_path,
)
from pypsa_app.backend.services.run_status import (
    REASON_NONZERO_EXIT,
    REASON_PREPARATION_FAILED,
    TERMINAL_STATUSES,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks import run_local
from snakedispatch.caching import output_cache_path, storage_prefix_path
from tests.helpers.flows import new_flow_run
from tests.helpers.git import git
from tests.helpers.waiting import wait_for

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.prefect

API = "/runs"
JSON = {"Accept": "application/json"}


@pytest.fixture
def app(app_factory) -> FastAPI:
    """A migrated database plus the admin user, with data_dir under tmp_path.

    Only the runs router: local runs never talk to an ASGI-mounted
    snakedispatch, so nothing here mounts one.
    """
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


def _project(db: Session, **kwargs) -> Project:
    user = db.scalar(select(User).where(User.username == "system"))
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}", user_id=user.id, **kwargs)
    db.add(project)
    db.commit()
    return project


def _materialize_clone(project: Project, origin: Path) -> None:
    """Clone ``origin`` into the project's workdir, standing in for the
    workspace-creation step a real run now requires before submission."""
    workdir = project_dir(project)
    workdir.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "clone", str(origin), str(workdir)], check=True, capture_output=True
    )


def _spec(
    project: Project, workflow_url: str, git_ref: str | None = None
) -> run_local.RunSpec:
    """A RunSpec for ``project``, the way ``_spec_from`` would build it."""
    return run_local.RunSpec(
        run_id=uuid.uuid4(),
        project_id=project.id,
        workdir=project_dir(project),
        in_place=project.path is not None,
        snkmt_db=snkmt_db_path(project),
        workflow_url=workflow_url,
        git_ref=git_ref,
        configfile=None,
        snakemake_args=[],
        extra_files={},
    )


def add_local_backend(db: Session) -> SnakedispatchBackend:
    existing = db.scalar(
        select(SnakedispatchBackend).where(
            SnakedispatchBackend.url == LOCAL_BACKEND_URL
        )
    )
    if existing:
        return existing
    backend = SnakedispatchBackend(name="local", url=LOCAL_BACKEND_URL, is_active=True)
    db.add(backend)
    db.commit()
    return backend


# --- workdir preparation ---------------------------------------------------


def test_prepare_workdir_without_a_clone_fails_loudly(
    db: Session, origin_repo: Path
) -> None:
    """The workspace task is the only clone-maker now: a run flow that finds
    no clone fails preparation rather than cloning one itself."""
    project = _project(db)

    with pytest.raises(run_local.PreparationError, match="has no workflow clone"):
        run_local._prepare_workdir(_spec(project, str(origin_repo), None))


def test_prepare_workdir_reuses_an_existing_clone(
    db: Session, origin_repo: Path
) -> None:
    project = _project(db)
    _materialize_clone(project, origin_repo)
    first = run_local._prepare_workdir(_spec(project, str(origin_repo), None))
    (first.path / "results").mkdir()
    (first.path / "results" / "out.csv").write_text("kept\n")

    second = run_local._prepare_workdir(_spec(project, str(origin_repo), None))

    assert second.path == first.path
    assert second.sha == _head_sha(origin_repo)
    assert (second.path / "results" / "out.csv").read_text() == "kept\n"


def test_prepare_workdir_runs_a_registered_directory_in_place(
    db: Session, origin_repo: Path
) -> None:
    """No clone, no checkout: HEAD is recorded and the tree is left alone."""
    project = _project(db, path=str(origin_repo))
    (origin_repo / "Snakefile").write_text("rule all:\n    shell: 'edited'\n")

    info = run_local._prepare_workdir(_spec(project, str(origin_repo), "main"))

    assert info.path == origin_repo
    assert info.sha == _head_sha(origin_repo)
    assert info.dirty is True
    assert "edited" in (origin_repo / "Snakefile").read_text()
    exclude = origin_repo / ".git" / "info" / "exclude"
    assert ".pypsa-app/" in exclude.read_text().splitlines()


def test_prepare_workdir_refuses_a_registered_directory_without_git(
    db: Session, tmp_path: Path
) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    project = _project(db, path=str(plain))

    with pytest.raises(run_local.PreparationError, match="not a git repository"):
        run_local._prepare_workdir(_spec(project, str(plain)))


# --- a fake pixi on PATH, driving the flow for real -------------------------
#
# A stand-in for pixi: answers the snkmt-logger probe, emits log lines, drops a
# canned snkmt database where the flow told it to, and exits with the code the
# test asked for.
_PIXI_SHIM = """#!/bin/bash
if [ "$2" = "python" ]; then
  exit "${SHIM_PROBE_EXIT:-0}"
fi
printf '%s\\n' "$@" > "$SHIM_ARGV_LOG"
if [ -n "$SHIM_ENV_LOG" ]; then
  printf '%s' "$SNAKEMAKE_OUTPUT_CACHE" > "$SHIM_ENV_LOG"
fi
echo "snakemake starting"
db=""
prev=""
for a in "$@"; do
  if [ "$prev" = "--logger-snkmt-db" ]; then db="$a"; fi
  prev="$a"
done
if [ -n "$SHIM_SNKMT_SRC" ] && [ -n "$db" ]; then
  mkdir -p "$(dirname "$db")"
  cp "$SHIM_SNKMT_SRC" "$db"
fi
if [ -n "$SHIM_SLEEP_PIDFILE" ]; then
  sleep 300 &
  echo $! > "$SHIM_SLEEP_PIDFILE"
  # Tell the flow's process (our parent) that the workflow is now running, so
  # a cancellation test can signal at a deterministic moment.
  if [ -n "$SHIM_SIGNAL_PARENT" ]; then kill -"$SHIM_SIGNAL_PARENT" $PPID; fi
  wait
fi
echo "snakemake done"
exit "${SHIM_EXIT:-0}"
"""


class _Pixi:
    """The fake pixi on PATH, plus what the last invocation was given."""

    def __init__(self, argv_log: Path, env_log: Path) -> None:
        self.argv_log = argv_log
        self.env_log = env_log

    def argv(self) -> list[str]:
        return self.argv_log.read_text().splitlines()

    def env(self) -> str:
        """The value $SNAKEMAKE_OUTPUT_CACHE held in the last invocation."""
        return self.env_log.read_text()


@pytest.fixture
def pixi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Pixi:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    shim = bindir / "pixi"
    shim.write_text(_PIXI_SHIM)
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    argv_log = tmp_path / "pixi-argv.log"
    monkeypatch.setenv("SHIM_ARGV_LOG", str(argv_log))
    env_log = tmp_path / "pixi-env.log"
    monkeypatch.setenv("SHIM_ENV_LOG", str(env_log))
    return _Pixi(argv_log, env_log)


def _canned_snkmt_db(path: Path, total: int, finished: int) -> Path:
    """A snkmt database with one workflow row, as the logger plugin writes it."""
    import sqlite3

    conn = sqlite3.connect(path)
    with conn:
        conn.execute(
            "CREATE TABLE workflows "
            "(id TEXT PRIMARY KEY, total_job_count INTEGER, jobs_finished INTEGER)"
        )
        conn.execute("INSERT INTO workflows VALUES ('wf-1', ?, ?)", (total, finished))
    conn.close()
    return path


def _queued_run(db: Session, project: Project, workflow: str, **kwargs) -> Run:
    """A QUEUED run whose id is a fresh Prefect flow run's id."""
    flow_run = new_flow_run(run_local.run_workflow_local_flow)
    user = db.scalar(select(User).where(User.username == "system"))
    run = Run(
        id=flow_run.id,
        user_id=user.id,
        project_id=project.id,
        workflow=workflow,
        status=RunStatus.QUEUED,
        **kwargs,
    )
    db.add(run)
    db.commit()
    run.flow_run = flow_run
    return run


def _execute(run: Run):
    from prefect.flow_engine import run_flow

    return run_flow(run_local.run_workflow_local_flow, flow_run=run.flow_run)


def test_completed_run_records_exit_code_counts_and_pin(
    db: Session, origin_repo: Path, pixi: _Pixi, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv(
        "SHIM_SNKMT_SRC", str(_canned_snkmt_db(tmp_path / "canned.db", 7, 7))
    )
    project = _project(db)
    _materialize_clone(project, origin_repo)
    run = _queued_run(db, project, str(origin_repo), configfile="config/test.yaml")

    _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.exit_code == 0
    assert row.status_reason is None
    assert (row.total_job_count, row.jobs_finished) == (7, 7)
    assert row.started_at is not None
    assert row.completed_at is not None
    assert row.git_sha == _head_sha(origin_repo)
    assert row.git_dirty is False
    assert db.get(Project, project.id).workflow_sha == _head_sha(origin_repo)
    assert snkmt_db_path(project).is_file()
    argv = pixi.argv()
    assert argv[:3] == ["run", "snakemake", "--logger"]
    assert "--logger-snkmt-db" in argv
    assert argv[argv.index("--configfile") + 1] == "config/test.yaml"


def test_provisioned_run_gets_cache_flags_and_env_before_configfile(
    db: Session, origin_repo: Path, pixi: _Pixi
) -> None:
    project = _project(db)
    _materialize_clone(project, origin_repo)
    run = _queued_run(db, project, str(origin_repo), configfile="config/test.yaml")

    _execute(run)

    argv = pixi.argv()
    cache_dir = str(snakemake_cache_dir())
    cache_index = argv.index("--cache")
    assert argv[cache_index : cache_index + 3] == [
        "--cache",
        "--local-storage-prefix",
        storage_prefix_path(cache_dir),
    ]
    assert cache_index < argv.index("--configfile")
    assert pixi.env() == output_cache_path(cache_dir)
    assert Path(output_cache_path(cache_dir)).is_dir()
    assert Path(storage_prefix_path(cache_dir)).is_dir()


def test_registered_project_run_gets_no_cache_flags_or_env(
    db: Session, origin_repo: Path, pixi: _Pixi
) -> None:
    project = _project(db, path=str(origin_repo))
    run = _queued_run(db, project, str(origin_repo))

    _execute(run)

    argv = pixi.argv()
    assert "--cache" not in argv
    assert "--local-storage-prefix" not in argv
    assert pixi.env() == ""


def test_flow_entry_configures_logging(
    db: Session, origin_repo: Path, pixi: _Pixi, monkeypatch
) -> None:
    """A fresh flow-run subprocess never ran configure_logging itself."""
    calls: list[str] = []
    monkeypatch.setattr(run_local, "configure_logging", lambda fmt: calls.append(fmt))
    project = _project(db)
    _materialize_clone(project, origin_repo)
    run = _queued_run(db, project, str(origin_repo))

    _execute(run)

    assert calls == [settings.resolved_log_format]


def test_registered_project_run_leaves_the_registration_pin(
    db: Session, origin_repo: Path, pixi: _Pixi, tmp_path: Path, monkeypatch
) -> None:
    """HEAD moves with the user's commits, but the registration pin does not."""
    monkeypatch.setenv(
        "SHIM_SNKMT_SRC", str(_canned_snkmt_db(tmp_path / "canned.db", 1, 1))
    )
    project = _project(db, path=str(origin_repo), workflow_sha="pinned")
    (origin_repo / "extra.txt").write_text("x")
    git("add", "-A", cwd=origin_repo)
    git("commit", "-m", "second", cwd=origin_repo)
    run = _queued_run(db, project, str(origin_repo))

    _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.git_sha == _head_sha(origin_repo)
    assert row.git_dirty is False
    assert db.get(Project, project.id).workflow_sha == "pinned"
    assert snkmt_db_path(project) == origin_repo / ".pypsa-app" / "snkmt.db"
    assert snkmt_db_path(project).is_file()


def test_completion_fires_the_run_callback_once(
    db: Session, origin_repo: Path, pixi: _Pixi, monkeypatch
) -> None:
    """Before 3.2's callback fix, callback_url was inert for a local run:
    _finalize is the flow's only terminal-status writer, and it never told
    anyone."""
    project = _project(db)
    _materialize_clone(project, origin_repo)
    run = _queued_run(
        db, project, str(origin_repo), callback_url="http://listener.invalid/hook"
    )
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        run_local,
        "send_pending",
        lambda p: calls.append((p.payload["run_id"], p.payload["status"])),
    )

    _execute(run)

    assert calls == [(str(run.id), RunStatus.COMPLETED.value)]


def test_a_run_that_fails_before_execution_does_not_inherit_the_previous_runs_counts(
    db: Session, origin_repo: Path, pixi: _Pixi, tmp_path: Path, monkeypatch
) -> None:
    """_finalize must not read db_path for a run that never reached
    _reset_snkmt_db: that file still belongs to whichever run wrote it last."""
    monkeypatch.setenv(
        "SHIM_SNKMT_SRC", str(_canned_snkmt_db(tmp_path / "canned.db", 7, 7))
    )
    project = _project(db)
    _materialize_clone(project, origin_repo)
    first = _queued_run(db, project, str(origin_repo))
    _execute(first)
    db.expire_all()
    assert db.get(Run, first.id).total_job_count == 7  # sanity: real counts landed

    # The clone vanishes before the second run: _prepare_workdir raises
    # before _reset_snkmt_db ever touches db_path, which still holds the
    # first run's real counts.
    shutil.rmtree(project_dir(project) / ".git")
    second = _queued_run(db, project, str(origin_repo))
    with pytest.raises(run_local.PreparationError):
        _execute(second)

    db.expire_all()
    row = db.get(Run, second.id)
    assert row.status is RunStatus.FAILED
    assert row.total_job_count is None
    assert row.jobs_finished is None


def test_preparation_failure_stores_a_path_free_reason(
    db: Session, origin_repo: Path
) -> None:
    """The path-bearing detail stays in the raised exception and Prefect log
    only. The row gets the client-facing REASON_PREPARATION_FAILED string."""
    project = _project(db)
    run = _queued_run(db, project, str(origin_repo))

    with pytest.raises(run_local.PreparationError):
        _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_PREPARATION_FAILED
    assert str(project_dir(project)) not in row.status_reason


def test_nonzero_exit_fails_the_row_and_the_flow_run(
    db: Session, origin_repo: Path, pixi: _Pixi, monkeypatch
) -> None:
    monkeypatch.setenv("SHIM_EXIT", "3")
    project = _project(db)
    _materialize_clone(project, origin_repo)
    run = _queued_run(db, project, str(origin_repo))

    with pytest.raises(run_local.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.exit_code == 3
    assert row.completed_at is not None
    assert row.status_reason == REASON_NONZERO_EXIT.format(code=3)


def test_pre_terminal_row_aborts_before_launching_snakemake(
    db: Session, origin_repo: Path, pixi: _Pixi
) -> None:
    """A row already CANCELLED (by the cancel route) or CRASHED (by the
    reconcile poller) before this flow reaches ``_mark_running`` must not be
    resurrected into RUNNING with snakemake then actually launched on top of
    whatever it already settled as."""
    project = _project(db)
    _materialize_clone(project, origin_repo)
    run = _queued_run(db, project, str(origin_repo))
    run.status = RunStatus.CANCELLED
    run.status_reason = "already settled"
    db.commit()

    _execute(run)

    assert not pixi.argv_log.exists(), "snakemake must never have been launched"
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.started_at is None
    assert row.status_reason == "already settled"


def _wait_dead(pid: int, timeout: float = 10.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_cancellation_kills_the_process_group_and_cancels_the_row(
    db: Session, origin_repo: Path, pixi: _Pixi, tmp_path: Path, monkeypatch
) -> None:
    pidfile = tmp_path / "workflow-child.pid"
    monkeypatch.setenv("SHIM_SLEEP_PIDFILE", str(pidfile))
    # The workflow SIGTERMs this process once it is running, which is how a
    # Prefect runner cancels a flow run: the engine's handler turns it into a
    # TerminationSignal raised inside the flow.
    monkeypatch.setenv("SHIM_SIGNAL_PARENT", "TERM")
    project = _project(db)
    _materialize_clone(project, origin_repo)
    run = _queued_run(db, project, str(origin_repo))

    # Prefect re-delivers the signal to the previous handler on its way out,
    # which would otherwise kill the test session.
    previous = signal_module.signal(signal_module.SIGTERM, lambda *_: None)
    try:
        with pytest.raises(TerminationSignal):
            _execute(run)
    finally:
        signal_module.signal(signal_module.SIGTERM, previous)

    child_pid = int(pidfile.read_text().strip())
    assert _wait_dead(child_pid), "the workflow's process group outlived the flow"

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.completed_at is not None


# --- heartbeat ----------------------------------------------------------
#
# The main thread is blocked streaming the subprocess's stdout for the run's
# whole duration, so `process.supervise.heartbeat` (contracted in
# test_process.py) bumps the row's heartbeat instead. That's the reconcile
# poller's only way to tell a live local worker from one that got SIGKILLed.


def test_completed_run_gets_at_least_one_heartbeat_bump(
    db: Session, origin_repo: Path, pixi: _Pixi
) -> None:
    project = _project(db)
    _materialize_clone(project, origin_repo)
    run = _queued_run(db, project, str(origin_repo))

    _execute(run)

    db.expire_all()
    assert db.get(Run, run.id).heartbeat_at is not None


# --- the path a user takes: through the API ---------------------------------


def _wait_for_terminal_row(run_id: uuid.UUID, timeout: float = 30.0) -> Run:
    def _check() -> Run | None:
        with new_session() as session:
            row = session.get(Run, run_id)
        return row if row is not None and row.status in TERMINAL_STATUSES else None

    return wait_for(
        _check, timeout=timeout, message=f"run {run_id} never reached a terminal status"
    )


def test_local_run_completes_end_to_end_through_the_api(
    app: FastAPI,
    db: Session,
    origin_repo: Path,
    pixi: _Pixi,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The eager seam runs the dispatched flow for real: a real git clone, a
    real pixi subprocess (only snakemake itself is faked), and the terminal
    snapshot and logs the route surfaces come from that real execution."""
    monkeypatch.setenv(
        "SHIM_SNKMT_SRC", str(_canned_snkmt_db(tmp_path / "canned.db", 3, 3))
    )
    project = _project(db, workflow_url=str(origin_repo))
    _materialize_clone(project, origin_repo)
    add_local_backend(db)
    client = TestClient(app)

    res = client.post(f"{API}/", headers=JSON, json={"project_id": str(project.id)})
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["status"] == "QUEUED"
    run_id = uuid.UUID(body["id"])

    row = _wait_for_terminal_row(run_id)
    assert row.status is RunStatus.COMPLETED
    assert row.exit_code == 0
    assert row.git_sha == _head_sha(origin_repo)
    assert (row.total_job_count, row.jobs_finished) == (3, 3)

    detail = client.get(f"{API}/{run_id}")
    assert detail.status_code == 200
    assert detail.json()["status"] == "COMPLETED"

    logs = client.get(f"{API}/{run_id}/logs", params={"format": "text"})
    assert logs.status_code == 200
    assert "snakemake starting" in logs.text
    assert "snakemake done" in logs.text


def _wait_for_pidfile(path: Path, timeout: float = 60.0) -> int:
    def _check() -> int | None:
        if path.is_file():
            text = path.read_text().strip()
            if text:
                return int(text)
        return None

    return wait_for(_check, timeout=timeout, message=f"{path} was never written")


def _wait_for_deployment(name: str, timeout: float = 60) -> None:
    """Block until the serve loop has registered ``name`` with the API."""
    from prefect.client.orchestration import get_client

    async def _exists() -> bool:
        async with get_client() as client:
            try:
                await client.read_deployment_by_name(name)
            except Exception:  # noqa: BLE001
                return False
            return True

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if asyncio.run(_exists()):
            return
        time.sleep(0.5)
    raise AssertionError(f"deployment {name} never registered")


@pytest.mark.prefect_serve
def test_local_run_cancel_kills_the_workflow_subprocess_through_the_real_serve_loop(
    app: FastAPI,
    db: Session,
    origin_repo: Path,
    pixi: _Pixi,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real path: a serve-loop deployment worker runs the flow as a
    genuine subprocess, so cancelling it exercises Prefect's own cancellation
    manager (real signal delivery) rather than the eager seam's in-thread
    call, which nothing outside the process could ever signal.
    """
    from prefect.settings import PREFECT_SERVER_DATABASE_CONNECTION_URL

    from pypsa_app.backend.tasks.serving import RUN_DEPLOYMENT_NAME, LocalPrefect

    # The flow subprocess builds its own app Settings() straight from the
    # environment, not from this process's monkeypatched settings object.
    # DATABASE_URL is a server-mode setting, so local mode forbids it; DATA_DIR
    # is enough, since the subprocess derives {data_dir}/pypsa-app.db — the same
    # database this test's app already migrated and is serving requests against.
    monkeypatch.setenv("DATA_DIR", settings.data_dir)
    monkeypatch.setenv(
        "PREFECT_SERVER_DATABASE_CONNECTION_URL",
        PREFECT_SERVER_DATABASE_CONNECTION_URL.value(),
    )
    pidfile = tmp_path / "workflow-child.pid"
    monkeypatch.setenv("SHIM_SLEEP_PIDFILE", str(pidfile))

    project = _project(db, workflow_url=str(origin_repo))
    _materialize_clone(project, origin_repo)
    add_local_backend(db)

    LocalPrefect().start()
    _wait_for_deployment(f"run-workflow-local/{RUN_DEPLOYMENT_NAME}")

    client = TestClient(app)
    res = client.post(f"{API}/", headers=JSON, json={"project_id": str(project.id)})
    assert res.status_code == 201, res.text
    run_id = uuid.UUID(res.json()["id"])

    child_pid = _wait_for_pidfile(pidfile)

    cancel = client.post(f"{API}/{run_id}/cancel")
    assert cancel.status_code == 200, cancel.text

    assert _wait_dead(child_pid), "the workflow subprocess outlived cancellation"

    row = _wait_for_terminal_row(run_id)
    assert row.status is RunStatus.CANCELLED
