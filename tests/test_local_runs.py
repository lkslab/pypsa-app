"""How a run executes in local mode.

The first half still covers the vendored snakedispatch mounted in-process: a
full lifecycle through /api/v1/runs/ with the ComputeBackend stubbed, so no
real snakemake runs. The second half covers what replaces it, the
``run-workflow-local`` flow, driven directly under the Prefect test harness.
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from contextlib import contextmanager
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

if TYPE_CHECKING:
    from collections.abc import Iterator

import pypsa_app.backend.services.snakedispatch_inprocess as sip
import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.auth.authenticate import _auth_disabled_user_id
from pypsa_app.backend.main import create_app
from pypsa_app.backend.services import backend_registry as registry_module
from pypsa_app.backend.services.snakedispatch import (
    SnakedispatchClient,
    SnakedispatchError,
)
from pypsa_app.backend.services.snakedispatch_inprocess import (
    LOCAL_BACKEND_URL,
    InProcessSnakedispatchClient,
)

API = "/api/v1"
JSON = {"Accept": "application/json"}


@pytest.fixture
def stub_backend(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Replace LocalBackend with a stub so execute_job runs no snakemake."""
    from snakedispatch.backends.base import KeyedPrepareResult  # noqa: PLC0415

    work_dir = str(tmp_path / "work")
    backend = AsyncMock()
    backend.accepts_local_path = True
    backend.accepts_workdir_key = True
    backend.prepare = AsyncMock(return_value=(work_dir, "main", "abc123"))
    backend.prepare_in_place = AsyncMock(return_value=(work_dir, "main", "abc123"))
    backend.prepare_keyed = AsyncMock(
        return_value=KeyedPrepareResult(
            work_dir=work_dir, git_ref="main", git_sha="abc123", git_dirty=False
        )
    )
    backend.setup = AsyncMock()
    backend.launch = AsyncMock()
    backend.restore_cache = AsyncMock(return_value=False)
    backend.save_cache = AsyncMock()
    backend.list_workflow_files = AsyncMock(
        return_value=[{"path": "results/output.csv", "size": 1234}]
    )
    backend.sync_snkmt_db = AsyncMock()
    backend.check_job_status = AsyncMock(return_value=None)
    backend.cleanup = AsyncMock()
    backend.cleanup_in_place = AsyncMock()

    async def _monitor(job_id, work_dir, log_callback, byte_offset=0):  # noqa: ANN001, ANN202, ARG001
        log_callback("hello from run")
        return 0

    backend.monitor = AsyncMock(side_effect=_monitor)

    monkeypatch.setattr(
        "snakedispatch.backends.local.LocalBackend",
        lambda config: backend,  # noqa: ARG005
    )
    return backend


@pytest.fixture
def local_app(tmp_path, monkeypatch: pytest.MonkeyPatch, stub_backend):
    """A local-mode app with in-process snakedispatch live for the test."""
    monkeypatch.setattr(settings_module.settings, "mode", "local")
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(
        settings_module.settings, "database_url", f"sqlite:///{tmp_path}/test.db"
    )
    # The auth-disabled user is process-cached. Drop a prior test's stale row.
    _auth_disabled_user_id.cache_clear()
    with TestClient(create_app()) as client:
        yield client


def _create_project(client: TestClient) -> str:
    res = client.post(f"{API}/projects/", headers=JSON, json={"name": "p"})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _submit_run(client: TestClient, project_id: str | None = None) -> str:
    if project_id is None:
        project_id = _create_project(client)
    res = client.post(
        f"{API}/runs/",
        headers=JSON,
        json={
            "project_id": project_id,
            "workflow": "https://github.com/PyPSA/pypsa-eur",
        },
    )
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _poll_status(client: TestClient, run_id: str, target: str) -> str:
    for _ in range(100):
        res = client.get(f"{API}/runs/{run_id}", headers=JSON)
        assert res.status_code == 200, res.text
        status = res.json()["status"]
        if status == target:
            return status
        time.sleep(0.05)
    return status


def test_local_lists_exactly_one_backend_named_local(local_app: TestClient) -> None:
    res = local_app.get(f"{API}/runs/backends", headers=JSON)

    assert res.status_code == 200, res.text
    backends = res.json()
    assert len(backends) == 1
    assert backends[0]["name"] == "local"


def test_run_reaches_completed(local_app: TestClient) -> None:
    run_id = _submit_run(local_app)

    assert _poll_status(local_app, run_id, "COMPLETED") == "COMPLETED"


def test_log_streaming_returns_bytes(local_app: TestClient) -> None:
    run_id = _submit_run(local_app)
    _poll_status(local_app, run_id, "COMPLETED")

    res = local_app.get(f"{API}/runs/{run_id}/logs", params={"format": "text"})

    assert res.status_code == 200
    assert isinstance(res.content, bytes)
    assert b"hello from run" in res.content


def test_registry_builds_inprocess_only_for_local_url() -> None:
    registry_module.backend_registry.clear()
    local_id = uuid.uuid4()
    remote_id = uuid.uuid4()

    registry_module.backend_registry.register(local_id, "local", LOCAL_BACKEND_URL)
    registry_module.backend_registry.register(remote_id, "remote", "http://sd:8000")

    local_client = registry_module.backend_registry.get_client(local_id)
    remote_client = registry_module.backend_registry.get_client(remote_id)

    assert isinstance(local_client, InProcessSnakedispatchClient)
    assert isinstance(remote_client, SnakedispatchClient)
    assert not isinstance(remote_client, InProcessSnakedispatchClient)


def test_client_for_backend_stays_http_for_server_url() -> None:
    row = registry_module.SnakedispatchBackend(name="remote", url="http://sd:8000")

    client = registry_module.client_for_backend(row)

    assert type(client) is SnakedispatchClient


# --- streaming bridge, over a controllable fake stream -------------------
#
# ASGITransport surfaces app exceptions at the transport boundary and buffers
# the body, so a fake client that yields chunks lazily is the only way to drive
# a genuine post-headers body error and a full-queue stall through the bridge.


class _FakeResponse:
    def __init__(self, status: int, chunks, fail_after: int | None) -> None:  # noqa: ANN001
        self.status_code = status
        self._chunks = chunks
        self._fail_after = fail_after

    async def aiter_bytes(self) -> object:
        sent = 0
        for chunk in self._chunks:
            yield chunk
            sent += 1
            if self._fail_after is not None and sent == self._fail_after:
                msg = "boom mid stream"
                raise RuntimeError(msg)


class _FakeStreamCM:
    def __init__(self, response: _FakeResponse) -> None:
        self._response = response

    async def __aenter__(self) -> _FakeResponse:
        return self._response

    async def __aexit__(self, *exc: object) -> bool:
        return False


class _FakeClient:
    def __init__(self, response: _FakeResponse) -> None:
        self._response = response

    def stream(self, *_a: object, **_kw: object) -> _FakeStreamCM:
        return _FakeStreamCM(self._response)

    async def aclose(self) -> None:
        pass


@contextmanager
def _bridge_over(response: _FakeResponse) -> Iterator[InProcessSnakedispatchClient]:
    """Wire the in-process client to a fake stream on its own loop thread."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    prev = sip._state
    sip._state = sip._LocalState(
        loop=loop,
        thread=thread,
        store=None,
        backend=None,
        client=_FakeClient(response),
        tasks=[],
    )
    try:
        yield InProcessSnakedispatchClient(LOCAL_BACKEND_URL)
    finally:
        if sip._state is None:
            # A test already ran stop_local_snakedispatch(), tearing the loop
            # down. Just restore the previous state.
            sip._state = prev
        else:
            # Let any in-flight pump unwind before killing the loop, so teardown
            # does not race a task that is mid-await.
            for stream in list(sip._state.streams):
                stream.abandoned.set()
            deadline = time.time() + 5
            while sip._state.streams and time.time() < deadline:
                time.sleep(0.02)
            sip._state = prev
            loop.call_soon_threadsafe(loop.stop)
            thread.join(timeout=5)
            loop.close()


def _endless_chunks() -> Iterator[bytes]:
    while True:
        yield b"x" * 16


def test_midstream_error_raises_not_truncates() -> None:
    response = _FakeResponse(200, [b"chunk-1", b"chunk-2"], fail_after=2)
    with _bridge_over(response) as client:
        received: list[bytes] = []
        with pytest.raises(SnakedispatchError):
            # extend keeps the chunks delivered before the failure raises.
            received.extend(client._proxy_stream("/logs"))

    assert b"".join(received) == b"chunk-1chunk-2"


def test_early_abandonment_unblocks_the_pump() -> None:
    response = _FakeResponse(200, _endless_chunks(), fail_after=None)
    with _bridge_over(response) as client:
        gen = client._proxy_stream("/logs")
        assert next(gen)  # pull one chunk, then walk away
        gen.close()

        # The pump must notice the abandoned consumer and finish, freeing its
        # queue-put worker rather than blocking forever on the full queue.
        deadline = time.time() + 5
        while sip._state.streams and time.time() < deadline:
            time.sleep(0.05)
        assert not sip._state.streams


def test_stop_unblocks_a_live_consumer() -> None:
    response = _FakeResponse(200, _endless_chunks(), fail_after=None)
    with _bridge_over(response) as client:
        gen = client._proxy_stream("/logs")
        assert next(gen)  # a consumer is now mid-drain

        drained = threading.Event()

        def _consume() -> None:
            try:
                for _ in gen:
                    pass
            except SnakedispatchError:
                pass
            finally:
                drained.set()

        threading.Thread(target=_consume, daemon=True).start()

        # Teardown while the consumer is still draining must unblock it, not
        # hang it waiting for a sentinel the cancelled pump never sends.
        sip.stop_local_snakedispatch()

        assert drained.wait(timeout=5), "consumer hung after teardown"


# --- the local run flow --------------------------------------------------
#
# The flow is invoked directly under the session's Prefect harness against a
# real (local-path) git remote and a fake `pixi` on PATH, so what is exercised
# is the real workdir preparation, subprocess handling and row bookkeeping,
# with only snakemake itself faked.

import os
import subprocess
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import Project, Run, RunStatus, User
from pypsa_app.backend.services.project_workdir import snkmt_db_path
from pypsa_app.backend.services.workdir_git import workflow_dir
from pypsa_app.backend.tasks import run_flows


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    )
    return result.stdout


@pytest.fixture
def app(app_factory):
    """A migrated database plus the admin user, with data_dir under tmp_path."""
    return app_factory()


@pytest.fixture
def origin_repo(tmp_path: Path) -> Path:
    """A git remote with one commit, clonable by local path."""
    repo = tmp_path / "origin"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    (repo / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")
    return repo


def _head_sha(repo: Path) -> str:
    return _git(repo, "rev-parse", "HEAD").strip()


def _project(db: Session, **kwargs) -> Project:
    user = db.scalar(select(User).where(User.username == "system"))
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}", user_id=user.id, **kwargs)
    db.add(project)
    db.commit()
    return project


def test_prepare_workdir_clones_the_workflow(
    db: Session, origin_repo: Path
) -> None:
    project = _project(db)

    info = run_flows._prepare_workdir(project.id, str(origin_repo), None)

    assert info.path == workflow_dir(project.id)
    assert (info.path / "Snakefile").is_file()
    assert info.sha == _head_sha(origin_repo)
    assert info.dirty is False


def test_prepare_workdir_reuses_an_existing_clone(
    db: Session, origin_repo: Path
) -> None:
    project = _project(db)
    first = run_flows._prepare_workdir(project.id, str(origin_repo), None)
    (first.path / "results").mkdir()
    (first.path / "results" / "out.csv").write_text("kept\n")

    second = run_flows._prepare_workdir(project.id, str(origin_repo), None)

    assert second.path == first.path
    assert (second.path / "results" / "out.csv").read_text() == "kept\n"


def test_prepare_workdir_refuses_a_clone_bound_to_another_origin(
    db: Session, origin_repo: Path, tmp_path: Path
) -> None:
    project = _project(db)
    run_flows._prepare_workdir(project.id, str(origin_repo), None)

    with pytest.raises(run_flows.PreparationError, match="bound to origin"):
        run_flows._prepare_workdir(project.id, str(tmp_path / "elsewhere"), None)


def test_prepare_workdir_rejects_a_dirty_tree_on_ref_switch(
    db: Session, origin_repo: Path
) -> None:
    project = _project(db)
    clone = run_flows._prepare_workdir(project.id, str(origin_repo), None).path
    (clone / "Snakefile").write_text("rule all:\n    shell: 'false'\n")

    with pytest.raises(run_flows.PreparationError, match="local changes"):
        run_flows._prepare_workdir(project.id, str(origin_repo), "main")


def test_prepare_workdir_checks_out_the_requested_ref(
    db: Session, origin_repo: Path
) -> None:
    project = _project(db)
    run_flows._prepare_workdir(project.id, str(origin_repo), None)
    (origin_repo / "Snakefile").write_text("rule all:\n    shell: 'echo two'\n")
    _git(origin_repo, "commit", "-am", "second")

    info = run_flows._prepare_workdir(project.id, str(origin_repo), "main")

    assert info.sha == _head_sha(origin_repo)
    assert "echo two" in (info.path / "Snakefile").read_text()


# A stand-in for pixi: answers the snkmt-logger probe, emits log lines, drops a
# canned snkmt database where the flow told it to, and exits with the code the
# test asked for.
_PIXI_SHIM = """#!/bin/bash
if [ "$2" = "python" ]; then
  exit "${SHIM_PROBE_EXIT:-0}"
fi
printf '%s\\n' "$@" > "$SHIM_ARGV_LOG"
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

    def __init__(self, argv_log: Path) -> None:
        self.argv_log = argv_log

    def argv(self) -> list[str]:
        return self.argv_log.read_text().splitlines()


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
    return _Pixi(argv_log)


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


def _new_flow_run():
    """Register a flow run up front, so its id can be the Run's id."""
    from prefect.client.orchestration import get_client

    with get_client(sync_client=True) as client:
        return client.create_flow_run(run_flows.run_workflow_local_flow)


def _queued_run(db: Session, project: Project, workflow: str, **kwargs) -> Run:
    """A QUEUED run whose id is a fresh Prefect flow run's id."""
    flow_run = _new_flow_run()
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

    return run_flow(run_flows.run_workflow_local_flow, flow_run=run.flow_run)


def test_completed_run_records_exit_code_counts_and_pin(
    db: Session, origin_repo: Path, pixi: _Pixi, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv(
        "SHIM_SNKMT_SRC", str(_canned_snkmt_db(tmp_path / "canned.db", 7, 7))
    )
    project = _project(db)
    run = _queued_run(db, project, str(origin_repo), configfile="config/test.yaml")

    _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.exit_code == 0
    assert (row.total_job_count, row.jobs_finished) == (7, 7)
    assert row.started_at is not None
    assert row.completed_at is not None
    assert row.git_sha == _head_sha(origin_repo)
    assert row.git_dirty is False
    assert db.get(Project, project.id).workflow_sha == _head_sha(origin_repo)
    assert snkmt_db_path(project.id).is_file()
    argv = pixi.argv()
    assert argv[:3] == ["run", "snakemake", "--logger"]
    assert "--logger-snkmt-db" in argv
    assert argv[argv.index("--configfile") + 1] == "config/test.yaml"


def test_nonzero_exit_fails_the_row_and_the_flow_run(
    db: Session, origin_repo: Path, pixi: _Pixi, monkeypatch
) -> None:
    monkeypatch.setenv("SHIM_EXIT", "2")
    project = _project(db)
    run = _queued_run(db, project, str(origin_repo))

    with pytest.raises(run_flows.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.exit_code == 2
    assert row.completed_at is not None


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
    import signal as signal_module

    from prefect.exceptions import TerminationSignal

    pidfile = tmp_path / "workflow-child.pid"
    monkeypatch.setenv("SHIM_SLEEP_PIDFILE", str(pidfile))
    # The workflow SIGTERMs this process once it is running, which is how a
    # Prefect runner cancels a flow run: the engine's handler turns it into a
    # TerminationSignal raised inside the flow.
    monkeypatch.setenv("SHIM_SIGNAL_PARENT", "TERM")
    project = _project(db)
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
