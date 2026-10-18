"""Tests for the one run flow (`tasks/run_flow.py`), scripted end to end.

A flow run is registered up front so its id can be the `Run.id`, then driven
directly through Prefect's flow engine (`run_flow`) rather than through a
live compute backend. `FakeComputeBackend` (`tests/helpers/compute.py`)
stands in for the backend, patched onto both `run_flow.compute_backend_for`
and `backend_registry.compute_backend_for`, so the whole
prepare/launch/monitor/finalize pipeline runs in-process and fast. The real
`LocalComputeBackend` end-to-end cases (a genuine subprocess, only `pixi`
faked) live in `test_local_runs.py` instead.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from prefect.exceptions import TerminationSignal

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Project,
    Run,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
    utcnow,
)
from pypsa_app.backend.services.runs import control, storage
from pypsa_app.backend.services.runs import limits as limits_module
from pypsa_app.backend.services.runs.compute import (
    CollectResult,
    ComputeError,
    JobNotFoundError,
)
from pypsa_app.backend.services.runs.record import job_rows
from pypsa_app.backend.services.runs.status import (
    REASON_BACKEND_UNREACHABLE,
    REASON_JOB_UNKNOWN,
    REASON_NONZERO_EXIT,
    REASON_PREPARATION_FAILED,
    REASON_PROCESS_DIED,
    REASON_PULL_SKIPPED,
    REASON_SUBMIT_FAILED,
    REASON_TIMED_OUT,
)
from pypsa_app.backend.tasks import run_flow
from runner.models import HealthResponse, JobCreate, JobStatusResponse, TailResponse
from tests.helpers import evidence
from tests.helpers.compute import (
    BlockingCollectBackend,
    FakeComputeBackend,
    install_fake_backend,
)
from tests.helpers.flows import new_flow_run
from tests.helpers.git import mark_checkout

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.prefect

WORKFLOW_URL = "https://example.invalid/workflow.git"


@pytest.fixture
def app(app_factory):
    """A migrated database plus the admin user; no HTTP router needed."""
    return app_factory()


@pytest.fixture(autouse=True)
def _fast_monitor(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never actually sleep between monitor ticks."""
    monkeypatch.setattr(run_flow, "MONITOR_INTERVAL", 0.0)


def _project(db: Session, **kwargs: object) -> Project:
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}", **kwargs)
    db.add(project)
    db.commit()
    return project


def _make_clone_dir(project: Project) -> None:
    """A `.git` marker, all `prepare` checks for; no real git repo needed."""
    mark_checkout(project_dir(project))


def _backend(db: Session) -> ComputeBackendRow:
    backend = ComputeBackendRow(
        name=f"b-{uuid.uuid4().hex[:6]}",
        type=BackendType.SLURM_SSH,
        is_active=True,
    )
    db.add(backend)
    db.commit()
    return backend


def _queued_run(
    db: Session, project: Project, backend: ComputeBackendRow, **kwargs: object
) -> Run:
    flow_run = new_flow_run(run_flow.run_workflow_flow)
    run = Run(
        id=flow_run.id,
        project_id=project.id,
        backend_id=backend.id,
        workflow=kwargs.pop("workflow", WORKFLOW_URL),
        status=RunStatus.QUEUED,
        **kwargs,
    )
    db.add(run)
    db.commit()
    run.flow_run = flow_run
    return run


def _execute(run: Run):
    from prefect.flow_engine import run_flow as _run_flow

    return _run_flow(run_flow.run_workflow_flow, flow_run=run.flow_run)


# --- happy path -------------------------------------------------------------


def test_walks_queued_running_completed_with_console_and_job_rows(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(
        db,
        project,
        backend_row,
        configfile="config/test.yaml",
        snakemake_args=["--keep-going"],
    )
    event_tick_1 = (
        '{"event": "job_info", "jobid": 1, "rule": "solve"}\n'
        '{"event": "job_started", "jobs": [1], "ts": "2025-01-01T10:00:00+00:00"}\n'
    )
    event_tick_2 = (
        '{"event": "job_finished", "jobid": 1, "ts": "2025-01-01T10:00:05+00:00"}\n'
        '{"event": "progress", "done": 1, "total": 1}\n'
    )
    fake = FakeComputeBackend(
        statuses=[
            JobStatusResponse(job_id="x", state="queued"),
            JobStatusResponse(
                job_id="x", state="running", git_sha="abc123", git_dirty=False
            ),
            JobStatusResponse(
                job_id="x",
                state="exited",
                exit_code=0,
                git_sha="abc123",
                git_dirty=False,
            ),
        ],
        console=["line one\n", "line two\n"],
        events=[event_tick_1, event_tick_2],
    )
    install_fake_backend(monkeypatch, fake)

    _execute(run)

    assert fake.created[0][1].workdir_path == str(project_dir(project))
    assert fake.created[0][1].configfile == "config/test.yaml"
    assert fake.created[0][1].snakemake_args == ["--keep-going"]

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.started_at is not None
    assert row.completed_at is not None
    assert row.exit_code == 0
    assert row.git_sha == "abc123"
    assert row.git_dirty is False
    assert row.telemetry_missing is False

    log_text = storage.read_console_tail(run.id, 1 << 20)
    assert log_text == "line one\nline two\n"

    jobs = job_rows(db, run.id)
    assert len(jobs) == 1
    assert jobs[0].rule == "solve"
    assert jobs[0].status is RunJobStatus.COMPLETED
    assert row.jobs_finished == 1
    assert row.total_job_count == 1

    # Both console tail calls carried their offset forward, never re-reading
    # from 0 on the second tick.
    console_offsets = [
        offset for stream, offset in fake.tail_calls if stream == "console"
    ]
    assert console_offsets == [0, len("line one\n")]


# --- terminal outcomes --------------------------------------------------------


def test_exit_zero_with_no_events_is_completed_but_flagged_telemetry_missing(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        statuses=[JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        events=[],
    )
    install_fake_backend(monkeypatch, fake)

    _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.telemetry_missing is True


def test_launch_keeps_heartbeating_while_create_runs(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slurm-ssh `create` pushes the whole workdir before it returns, so a
    launch longer than the reconciler's stale window must not read as a dead
    worker: the heartbeat keeps bumping until `create` comes back."""
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)

    class _SlowCreate(FakeComputeBackend):
        def create(
            self, job_id: str, spec: JobCreate, keep: list[str]
        ) -> JobStatusResponse:
            time.sleep(0.3)
            return super().create(job_id, spec, keep)

    fake = _SlowCreate(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        events=['{"event": "progress", "done": 0, "total": 0}\n'],
    )
    install_fake_backend(monkeypatch, fake)
    monkeypatch.setattr(run_flow, "LAUNCH_HEARTBEAT_INTERVAL", 0.05)

    bump_calls: list[uuid.UUID] = []
    real_bump = run_flow.bump_heartbeat

    def _spy_bump(run_id: uuid.UUID) -> None:
        bump_calls.append(run_id)
        real_bump(run_id)

    monkeypatch.setattr(run_flow, "bump_heartbeat", _spy_bump)

    _execute(run)

    # One at flow start, then several more over the 0.3s create.
    assert bump_calls.count(run.id) >= 4
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED


def test_exited_nonzero_fails_the_row_and_the_flow_run(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=1)]
    )
    install_fake_backend(monkeypatch, fake)

    with pytest.raises(run_flow.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.exit_code == 1
    assert row.status_reason == REASON_NONZERO_EXIT.format(code=1)
    assert row.telemetry_missing is True


def test_failed_job_row_carries_the_rule_log_tail_after_the_flow(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    events = "".join(
        json.dumps(e) + "\n"
        for e in (
            {"event": "job_info", "jobid": 1, "rule": "solve"},
            {
                "event": "job_error",
                "jobid": 1,
                "message": "Error in rule solve:",
                "log": ["logs/solve.log"],
            },
        )
    )
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=1)],
        events=[events],
    )
    fake.workdir_files["logs/solve.log"] = (
        'Traceback (most recent call last):\n  File "a.py"\nValueError: infeasible\n'
    )
    install_fake_backend(monkeypatch, fake)

    with pytest.raises(run_flow.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    (job,) = job_rows(db, run.id)
    assert "== tail of logs/solve.log" in job.traceback
    assert job.error_message == "ValueError: infeasible\nError in rule solve:"


def test_exited_nonzero_with_a_control_file_reason_uses_it(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=1, reason="x")]
    )
    install_fake_backend(monkeypatch, fake)

    with pytest.raises(run_flow.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.exit_code == 1
    assert row.status_reason == "x"


def test_exited_zero_ignores_a_control_file_reason(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0, reason="x")]
    )
    install_fake_backend(monkeypatch, fake)

    _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.status_reason is None


def test_launch_4xx_refusal_detail_becomes_the_reason(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend([ComputeError(422, "profile missing")])
    install_fake_backend(monkeypatch, fake)

    with pytest.raises(ComputeError):
        _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == "profile missing"


def test_exited_without_exit_code_fails_process_died(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=None)]
    )
    install_fake_backend(monkeypatch, fake)

    with pytest.raises(run_flow.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_PROCESS_DIED


def test_job_not_found_mid_monitor_marks_row_crashed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobNotFoundError(404, "gone"),
        ]
    )
    install_fake_backend(monkeypatch, fake)

    with pytest.raises(run_flow.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CRASHED
    assert row.status_reason == REASON_JOB_UNKNOWN
    assert row.telemetry_missing is None


def test_transient_errors_under_threshold_keep_polling_and_bump_heartbeat(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [
            JobStatusResponse(job_id="x", state="running"),
            ComputeError(503, "backend restarting"),
            ComputeError(503, "backend restarting"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ]
    )
    install_fake_backend(monkeypatch, fake)

    _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.heartbeat_at is not None


def test_consecutive_transient_errors_past_threshold_marks_row_crashed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_flow, "_MAX_CONSECUTIVE_MONITOR_ERRORS", 3)
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [
            JobStatusResponse(job_id="x", state="running"),
            *([ComputeError(503, "still down")] * 10),
        ]
    )
    install_fake_backend(monkeypatch, fake)

    with pytest.raises(run_flow.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CRASHED
    assert row.status_reason == REASON_BACKEND_UNREACHABLE


# --- launch retries -----------------------------------------------------------


def test_create_failing_transiently_twice_then_succeeding_is_retried(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_flow.launch, "retry_delay_seconds", 0)
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [
            ComputeError(503, "backend restarting"),
            ComputeError(503, "backend restarting"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ]
    )
    install_fake_backend(monkeypatch, fake)

    _execute(run)

    assert len(fake.created) == 3
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED


def test_create_failing_permanently_fails_the_row_and_still_tries_a_cancel(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No job was ever created, so the cancel this still attempts is a
    no-op on a real backend (a swallowed 404 in `_best_effort_cancel`) — the
    flow cannot tell "create raised before the job exists" apart from
    "launch raised after create already made it", so it treats both alike
    rather than risk orphaning the second case (see the DB-write-failure
    test below).
    """
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend([ComputeError(500, "boom")])
    install_fake_backend(monkeypatch, fake)

    with pytest.raises(ComputeError):
        _execute(run)

    assert set(fake.cancelled) == {str(run.id)}
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_SUBMIT_FAILED


def test_launch_db_write_failing_after_create_still_cancels_the_live_job(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`backend.create()` inside `launch` succeeds (the job is live), but a
    later step in the same task — recording its status onto the row — then
    raises. That job must not be orphaned just because `launch` itself never
    returned: the flow still has to attempt a cancel on it.
    """
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend([JobStatusResponse(job_id="x", state="running")])
    install_fake_backend(monkeypatch, fake)

    def _boom(*_args: object, **_kwargs: object) -> None:
        msg = "db write blew up"
        raise RuntimeError(msg)

    monkeypatch.setattr(run_flow, "apply_backend_status", _boom)

    with pytest.raises(RuntimeError, match="db write blew up"):
        _execute(run)

    assert len(fake.created) == 1
    assert set(fake.cancelled) == {str(run.id)}
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_SUBMIT_FAILED


# --- pre-terminal and mid-flight cancellation --------------------------------


def test_row_already_cancelled_before_launch_returns_without_callback(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(
        db, project, backend_row, callback_url="http://listener.invalid/hook"
    )
    run.status = RunStatus.CANCELLED
    run.status_reason = "already settled"
    db.commit()
    fake = FakeComputeBackend([JobStatusResponse(job_id="x", state="queued")])
    install_fake_backend(monkeypatch, fake)
    calls: list[str] = []
    monkeypatch.setattr(
        run_flow,
        "send_pending",
        lambda p: p is not None and calls.append(p.payload["run_id"]),
    )

    _execute(run)

    assert calls == []
    assert fake.created == []
    assert fake.cancelled == []
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.status_reason == "already settled"


class _RouteCancelsAfterFirstTick(FakeComputeBackend):
    """Simulates the cancel route settling the row between two monitor ticks."""

    def __init__(
        self, statuses: list[JobStatusResponse | Exception], run_id: uuid.UUID
    ) -> None:
        super().__init__(statuses)
        self._run_id = run_id
        self._cancelled_row = False

    def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        result = super().status(job_id, workdir)
        if not self._cancelled_row:
            with new_session() as db:
                run = db.get(Run, self._run_id)
                run.status = RunStatus.CANCELLED
                run.status_reason = "cancelled by route"
                run.completed_at = utcnow()
                db.commit()
            self._cancelled_row = True
        return result


def test_row_cancelled_by_route_mid_monitor_does_not_double_fire(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(
        db, project, backend_row, callback_url="http://listener.invalid/hook"
    )
    fake = _RouteCancelsAfterFirstTick(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ],
        run.id,
    )
    fake._console = ["tail-after-cancel\n"]
    install_fake_backend(monkeypatch, fake)
    calls: list[str] = []
    monkeypatch.setattr(
        run_flow,
        "send_pending",
        lambda p: p is not None and calls.append(p.payload["run_id"]),
    )

    _execute(run)

    assert calls == []
    assert fake.cancelled == [str(run.id)]
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.status_reason == "cancelled by route"
    assert row.telemetry_missing is None
    assert "tail-after-cancel\n" in storage.read_console_tail(run.id, 1 << 20)


class _CancelsThenReports(FakeComputeBackend):
    """Settles the row through the cancel service on the first `status` call."""

    def __init__(
        self,
        statuses: list[JobStatusResponse | Exception],
        run_id: uuid.UUID,
        callbacks: list,
    ) -> None:
        super().__init__(statuses)
        self._run_id = run_id
        self._callbacks = callbacks
        self._done = False

    def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        if not self._done:
            self._done = True
            with new_session() as other:
                outcome = control.cancel_run(other, other.get(Run, self._run_id))
            self._callbacks.append(outcome.callback)
        return super().status(job_id, workdir)


def test_cancel_racing_a_monitor_failed_leaves_the_row_cancelled(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(
        db, project, backend_row, callback_url="http://listener.invalid/hook"
    )
    cancel_callbacks: list = []
    fake = _CancelsThenReports(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=143),
        ],
        run.id,
        cancel_callbacks,
    )
    install_fake_backend(monkeypatch, fake)
    calls: list[str] = []
    monkeypatch.setattr(
        run_flow, "send_pending", lambda p: p is not None and calls.append(p.payload)
    )

    _execute(run)  # would raise WorkflowFailedError had the flow ended FAILED

    assert calls == []
    assert [c.payload["status"] for c in cancel_callbacks] == ["CANCELLED"]
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.status_reason is None
    assert row.exit_code is None


def test_lease_wait_ends_when_the_row_is_cancelled_mid_wait(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits_module, "ACQUIRE_ATTEMPT_SECONDS", 0.05)
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)

    asyncio.run(limits_module.ensure_run_limits(project_id=project.id))
    holder = limits_module.acquire_run_slots(project.id, vm=False, on_wait=lambda: None)

    real_bump = run_flow.bump_heartbeat
    bumps: list[uuid.UUID] = []

    def _bump_then_cancel(run_id: uuid.UUID) -> None:
        real_bump(run_id)
        bumps.append(run_id)
        if len(bumps) == 3:  # flow start, then two waits
            with new_session() as other:
                control.cancel_run(other, other.get(Run, run_id))

    monkeypatch.setattr(run_flow, "bump_heartbeat", _bump_then_cancel)

    _execute(run)

    assert fake.created == []
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED
    # The other run's lock is untouched.
    assert limits_module.renew_lease(holder) is True
    limits_module.release_lease(holder)


@pytest.mark.parametrize(("keep", "expected"), [(["/data/"], ["/data/"]), (None, [])])
def test_run_keep_reaches_backend_create(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    keep: list[str] | None,
    expected: list[str],
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(db, project, _backend(db), keep=keep)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)

    _execute(run)

    assert fake.created_keep == [expected]


def test_run_cancelled_before_launch_pulls_nothing(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(db, project, _backend(db))
    run.status = RunStatus.CANCELLED
    db.commit()
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)

    _execute(run)

    assert fake.created == []
    assert fake.collected == []


def test_adoption_settled_while_waiting_for_slots_records_the_skipped_pull(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits_module, "ACQUIRE_ATTEMPT_SECONDS", 0.05)
    project = _project(db)
    _make_clone_dir(project)
    run = _running_run(db, project, _backend(db))
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)

    asyncio.run(limits_module.ensure_run_limits(project_id=project.id))
    holder = limits_module.acquire_run_slots(project.id, vm=False, on_wait=lambda: None)

    real_bump = run_flow.bump_heartbeat
    bumps: list[uuid.UUID] = []

    def _bump_then_cancel(run_id: uuid.UUID) -> None:
        real_bump(run_id)
        bumps.append(run_id)
        if len(bumps) == 3:  # flow start, then two waits
            with new_session() as other:
                control.cancel_run(other, other.get(Run, run_id))

    monkeypatch.setattr(run_flow, "bump_heartbeat", _bump_then_cancel)

    try:
        _adopt(run)
    finally:
        limits_module.release_lease(holder)

    assert fake.collected == []
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert REASON_PULL_SKIPPED in (row.status_reason or "")


def test_duration_timeout_written_by_another_writer_stops_the_job_and_keeps_its_reason(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(
        db, project, backend_row, callback_url="http://listener.invalid/hook"
    )

    class _TimesOut(FakeComputeBackend):
        done = False

        def status(self, job_id: str, workdir: str) -> JobStatusResponse:
            if not self.done:
                self.done = True
                with new_session() as other:
                    row = other.get(Run, run.id)
                    row.status = RunStatus.FAILED
                    row.status_reason = REASON_TIMED_OUT
                    other.commit()
            return super().status(job_id, workdir)

    fake = _TimesOut(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=143),
        ]
    )
    install_fake_backend(monkeypatch, fake)
    calls: list[str] = []
    monkeypatch.setattr(
        run_flow, "send_pending", lambda p: p is not None and calls.append(p.payload)
    )

    # The row settled FAILED, so the flow run ends failed with it.
    with pytest.raises(run_flow.WorkflowFailedError):
        _execute(run)

    assert fake.cancelled == [str(run.id)]
    assert calls == []
    assert fake.collected
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_TIMED_OUT


def test_monitor_gives_up_waiting_for_exit_after_the_settled_timeout(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_flow, "_SETTLED_EXIT_TIMEOUT", 0.2)
    monkeypatch.setattr(run_flow, "MONITOR_INTERVAL", 0.05)
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    # Never reports `exited`, even after the stop.
    fake = _CancelsThenReports(
        [JobStatusResponse(job_id="x", state="running")], run.id, []
    )
    install_fake_backend(monkeypatch, fake)

    _execute(run)

    assert fake.cancelled == [str(run.id)]
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED


def test_monitor_returns_at_the_settled_deadline_despite_transient_errors(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_flow, "_SETTLED_EXIT_TIMEOUT", 0.2)
    monkeypatch.setattr(run_flow, "MONITOR_INTERVAL", 0.05)
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    # After the settled-elsewhere stop, every poll errors transiently.
    fake = _CancelsThenReports(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="running"),
            *([ComputeError(503, "down")] * 200),
        ],
        run.id,
        [],
    )
    install_fake_backend(monkeypatch, fake)

    _execute(run)  # returns at the deadline, not after the 120-error cap

    assert fake.cancelled == [str(run.id)]
    assert fake._position < run_flow._MAX_CONSECUTIVE_MONITOR_ERRORS
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED


class _SettlesDuringCreate(FakeComputeBackend):
    """Cancels the row from a second session while `create` is in flight."""

    def __init__(
        self, statuses: list[JobStatusResponse | Exception], run_id: uuid.UUID
    ) -> None:
        super().__init__(statuses)
        self._run_id = run_id

    def create(self, job_id: str, spec: object, keep: list[str]) -> JobStatusResponse:
        result = super().create(job_id, spec, keep)  # type: ignore[arg-type]
        with new_session() as other:
            row = other.get(Run, self._run_id)
            row.status = RunStatus.CANCELLED
            row.completed_at = utcnow()
            other.commit()
        return result


def test_row_settled_while_create_is_in_flight_cancels_the_created_job(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(
        db, project, backend_row, callback_url="http://listener.invalid/hook"
    )
    fake = _SettlesDuringCreate(
        [JobStatusResponse(job_id="x", state="running")], run.id
    )
    install_fake_backend(monkeypatch, fake)
    calls: list[dict] = []
    monkeypatch.setattr(
        run_flow, "send_pending", lambda p: p is not None and calls.append(p.payload)
    )

    _execute(run)

    assert len(fake.created) == 1
    # Repeat cancels are idempotent by design, so only the job matters.
    assert set(fake.cancelled) == {str(run.id)}
    assert calls == []
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED


def test_row_settled_reads_failing_count_as_not_settled(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _boom() -> None:
        msg = "db blip"
        raise RuntimeError(msg)

    monkeypatch.setattr(run_flow, "new_session", _boom)
    run_id = uuid.uuid4()

    assert run_flow._row_settled(run_id) is False
    assert any(
        r.levelname == "WARNING" and r.exc_info and str(run_id) in r.getMessage()
        for r in caplog.records
    )


def _row_at_collect(run_id: uuid.UUID, seen: list[dict[str, object]]) -> None:
    """Snapshot the row (status, completed_at, lease) as `collect` sees it."""
    with new_session() as peek:
        row = peek.get(Run, run_id)
        seen.append(
            {
                "status": row.status,
                "completed_at": row.completed_at,
                "lease": row.concurrency_lease_id,
            }
        )


def test_fresh_terminal_fires_the_callback_exactly_once_after_the_pull(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(
        db, project, backend_row, callback_url="http://listener.invalid/hook"
    )
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)
    order: list[str] = []
    seen: list[dict[str, object]] = []
    calls: list[tuple[str, str]] = []

    def _on_collect() -> None:
        order.append("collect")
        _row_at_collect(run.id, seen)

    fake.on_collect = _on_collect

    def _send(p: object) -> None:
        if p is not None:
            order.append("callback")
            calls.append((p.payload["run_id"], p.payload["status"]))  # type: ignore[attr-defined]

    monkeypatch.setattr(run_flow, "send_pending", _send)

    _execute(run)

    assert calls == [(str(run.id), RunStatus.COMPLETED.value)]
    assert order == ["collect", "callback"]
    assert seen[0]["status"] is RunStatus.RUNNING
    assert seen[0]["completed_at"] is None
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.completed_at is not None


def test_failed_run_is_still_running_during_the_pull_and_calls_back_after(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(
        db, project, backend_row, callback_url="http://listener.invalid/hook"
    )
    fake = FakeComputeBackend(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=2),
        ]
    )
    install_fake_backend(monkeypatch, fake)
    order: list[str] = []
    seen: list[dict[str, object]] = []
    calls: list[str] = []

    def _on_collect() -> None:
        order.append("collect")
        _row_at_collect(run.id, seen)

    fake.on_collect = _on_collect

    def _send(p: object) -> None:
        if p is not None:
            order.append("callback")
            calls.append(p.payload["status"])  # type: ignore[attr-defined]

    monkeypatch.setattr(run_flow, "send_pending", _send)

    with pytest.raises(run_flow.WorkflowFailedError):
        _execute(run)

    assert order == ["collect", "callback"]
    assert calls == [RunStatus.FAILED.value]
    assert seen[0]["status"] is RunStatus.RUNNING
    assert seen[0]["completed_at"] is None
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.exit_code == 2


def test_instant_exit_at_launch_completes_with_started_at_backfilled(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(
        db, project, backend_row, callback_url="http://listener.invalid/hook"
    )
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)
    calls: list[str] = []
    monkeypatch.setattr(
        run_flow,
        "send_pending",
        lambda p: p is not None and calls.append(p.payload["status"]),
    )

    _execute(run)

    assert calls == [RunStatus.COMPLETED.value]
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.started_at is not None
    assert row.completed_at is not None


def test_lease_is_held_during_the_pull_and_released_after_the_terminal_write(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)
    order: list[str] = []
    seen: list[dict[str, object]] = []

    def _on_collect() -> None:
        order.append("collect")
        _row_at_collect(run.id, seen)

    fake.on_collect = _on_collect

    real_release = limits_module.release_lease

    def _spy_release(lease_id: uuid.UUID) -> None:
        with new_session() as peek:
            terminal = peek.get(Run, run.id).status is RunStatus.COMPLETED
        order.append("release+terminal" if terminal else "release")
        real_release(lease_id)

    monkeypatch.setattr(limits_module, "release_lease", _spy_release)

    _execute(run)

    assert seen[0]["lease"] is not None
    assert order == ["collect", "release+terminal"]


def test_adoption_of_an_exited_job_pulls_while_running_then_settles_once(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _running_run(
        db, project, backend_row, callback_url="http://listener.invalid/hook"
    )
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)
    order: list[str] = []
    seen: list[dict[str, object]] = []

    def _on_collect() -> None:
        order.append("collect")
        _row_at_collect(run.id, seen)

    fake.on_collect = _on_collect
    monkeypatch.setattr(
        run_flow,
        "send_pending",
        lambda p: p is not None and order.append("callback"),
    )

    _adopt(run)

    assert order == ["collect", "callback"]
    assert seen[0]["status"] is RunStatus.RUNNING
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED


def test_row_cancelled_by_route_mid_monitor_still_pulls_and_keeps_cancelled(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(
        db, project, backend_row, callback_url="http://listener.invalid/hook"
    )
    fake = _RouteCancelsAfterFirstTick(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ],
        run.id,
    )
    install_fake_backend(monkeypatch, fake)
    calls: list[object] = []
    monkeypatch.setattr(
        run_flow, "send_pending", lambda p: p is not None and calls.append(p)
    )

    _execute(run)

    assert len(fake.collected) == 1
    assert calls == []
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED


def test_the_callback_goes_out_only_after_the_outputs_are_pulled(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`monitor` settles the row the moment the job exits, but the callback
    it earns waits for `finalize`'s pull: on a remote backend the callback's
    receivers (the study settlement) read the pulled results."""
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(
        db, project, backend_row, callback_url="http://listener.invalid/hook"
    )
    order: list[str] = []

    class _Ordered(FakeComputeBackend):
        def collect(
            self, job_id: str, workdir: str, pull: list[str] | None
        ) -> CollectResult:
            order.append("collect")
            return super().collect(job_id, workdir, pull)

    fake = _Ordered(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ]
    )
    install_fake_backend(monkeypatch, fake)
    monkeypatch.setattr(
        run_flow,
        "send_pending",
        lambda p: p is not None and order.append(f"callback:{p.payload['status']}"),
    )

    _execute(run)

    assert order == ["collect", "callback:COMPLETED"]


# --- collect / pull -----------------------------------------------------


def test_finalize_calls_collect_once_with_the_runs_pull_patterns(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row, pull=["results/**", "logs/**"])
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)

    seen: list[dict[str, object]] = []
    fake.on_collect = lambda: _row_at_collect(run.id, seen)

    _execute(run)

    assert fake.collected == [
        (str(run.id), str(project_dir(project)), ["results/**", "logs/**"])
    ]
    assert [s["status"] for s in seen] == [RunStatus.RUNNING]


def test_collect_results_skipped_paths_land_on_the_row(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        collect_result=CollectResult(skipped_paths=["results/kept.nc"]),
    )
    install_fake_backend(monkeypatch, fake)

    _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.skipped_paths == ["results/kept.nc"]


def test_pull_error_on_a_row_settled_elsewhere_leaves_it_as_the_other_writer_set_it(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row settled mid-flight (a route cancel) keeps its status and its
    reason even though `finalize` still pulls and the pull fails.
    """
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)

    class _SettlesMidFlight(FakeComputeBackend):
        def status(self, job_id: str, workdir: str) -> JobStatusResponse:
            with new_session() as other:
                row = other.get(Run, run.id)
                row.status = RunStatus.CANCELLED
                row.status_reason = "already settled"
                other.commit()
            return super().status(job_id, workdir)

    fake = _SettlesMidFlight(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ],
        collect_result=ComputeError(502, "backend unreachable"),
    )
    install_fake_backend(monkeypatch, fake)

    _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.status_reason == "already settled"


def test_pull_failure_after_a_clean_exit_settles_failed_with_the_pull_reason(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(
        db, project, backend_row, callback_url="http://listener.invalid/hook"
    )
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        collect_result=ComputeError(502, "backend unreachable"),
    )
    install_fake_backend(monkeypatch, fake)
    calls: list[str] = []
    monkeypatch.setattr(
        run_flow,
        "send_pending",
        lambda p: p is not None and calls.append(p.payload["status"]),
    )

    with pytest.raises(run_flow.WorkflowFailedError):
        _execute(run)

    assert calls == [RunStatus.FAILED.value]
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.exit_code == 0
    assert row.status_reason == "pull failed: backend unreachable"


def test_pull_failure_after_a_nonzero_exit_appends_to_the_exit_reason(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=2)],
        collect_result=ComputeError(502, "backend unreachable"),
    )
    install_fake_backend(monkeypatch, fake)

    with pytest.raises(run_flow.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.exit_code == 2
    assert row.status_reason == (
        f"{REASON_NONZERO_EXIT.format(code=2)}; pull failed: backend unreachable"
    )


def test_adoption_with_a_failing_pull_settles_failed_with_the_pull_reason(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _running_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        collect_result=ComputeError(502, "backend unreachable"),
    )
    install_fake_backend(monkeypatch, fake)

    with pytest.raises(run_flow.WorkflowFailedError):
        _adopt(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == "pull failed: backend unreachable"


def test_a_long_pull_keeps_bumping_the_heartbeat_while_the_run_stays_running(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)
    monkeypatch.setattr(run_flow, "PULL_HEARTBEAT_INTERVAL", 0.05)
    beats: list[object] = []
    statuses: list[RunStatus] = []

    def _heartbeat() -> None:
        with new_session() as peek:
            row = peek.get(Run, run.id)
            beats.append(row.heartbeat_at)
            statuses.append(row.status)

    def _on_collect() -> None:
        _heartbeat()
        time.sleep(0.3)
        _heartbeat()

    fake.on_collect = _on_collect

    _execute(run)

    assert beats[1] > beats[0]
    assert statuses == [RunStatus.RUNNING, RunStatus.RUNNING]


class _CancellingFake(FakeComputeBackend):
    """Delivers a real SIGTERM to this process on the Nth `status` call.

    A genuine OS signal, not a directly-raised `TerminationSignal`: Prefect's
    own SIGTERM handler does bookkeeping before raising that a bare `raise`
    would skip.
    """

    def __init__(self, cancel_after: int) -> None:
        super().__init__([JobStatusResponse(job_id="x", state="running")])
        self._cancel_after = cancel_after
        self._calls = 0

    def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        self._calls += 1
        if self._calls >= self._cancel_after:
            os.kill(os.getpid(), signal.SIGTERM)
        return super().status(job_id, workdir)


def test_prefect_cancellation_cancels_the_job_and_marks_row_cancelled(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = _CancellingFake(cancel_after=1)
    install_fake_backend(monkeypatch, fake)

    # Prefect re-delivers the signal to the previous handler on its way out,
    # which would otherwise kill the test session.
    previous = signal.signal(signal.SIGTERM, lambda *_: None)
    try:
        with pytest.raises(TerminationSignal):
            _execute(run)
    finally:
        signal.signal(signal.SIGTERM, previous)

    assert set(fake.cancelled) == {str(run.id)}
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.completed_at is not None


# --- preparation ---------------------------------------------------------


def test_missing_clone_fails_preparation_before_any_create_call(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)

    with pytest.raises(run_flow.PreparationError):
        _execute(run)

    assert fake.created == []
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_PREPARATION_FAILED


# --- the project pin -------------------------------------------------------


def test_a_run_never_moves_the_project_pin(
    db: Session, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    project = _project(db, workflow_sha="sha1")
    _make_clone_dir(project)
    backend_row = _backend(db)

    second = _queued_run(db, project, backend_row)
    fake2 = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0, git_sha="sha2")]
    )
    install_fake_backend(monkeypatch, fake2)
    _execute(second)
    db.expire_all()
    assert db.get(Project, project.id).workflow_sha == "sha1"

    reg_dir = tmp_path / "registered"
    mark_checkout(reg_dir)
    reg_project = _project(db, path=str(reg_dir), workflow_sha="pinned")
    reg_run = _queued_run(db, reg_project, backend_row, workflow=str(reg_dir))
    fake3 = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0, git_sha="sha3")]
    )
    install_fake_backend(monkeypatch, fake3)
    _execute(reg_run)
    db.expire_all()
    assert db.get(Project, reg_project.id).workflow_sha == "pinned"


# --- _drain: byte-limit vs character-limit -----------------------------------


class _ByteMismatchTailBackend:
    """A `.tail`-only stub whose chunks are scripted by encoded byte length,
    not by ``len(data)``, so a full-byte-limit chunk built from multi-byte
    UTF-8 characters has fewer *characters* than `TAIL_LIMIT` even though it
    consumed exactly `TAIL_LIMIT` bytes.
    """

    def __init__(self, chunks: list[str]) -> None:
        self._chunks = chunks
        self.calls = 0

    def tail(
        self, job_id: str, workdir: str, stream: str, offset: int, limit: int = 65536
    ) -> TailResponse:
        text = self._chunks[self.calls]
        self.calls += 1
        consumed = len(text.encode("utf-8"))
        return TailResponse(
            stream=stream,
            offset=offset,
            next_offset=offset + consumed,
            data=text,
            exited=False,
        )


def test_drain_measures_consumed_bytes_not_characters() -> None:
    """A chunk that consumed exactly `TAIL_LIMIT` *bytes* (via multi-byte
    UTF-8) must not be mistaken for a short, final chunk: `_drain` has to
    keep reading, or a backlog spanning multiple chunks loses its remainder.
    """
    # Each "é" is 2 UTF-8 bytes, so this is exactly TAIL_LIMIT bytes but only
    # half as many characters.
    first = "é" * (run_flow.TAIL_LIMIT // 2)
    second = "tail-remainder"
    backend = _ByteMismatchTailBackend([first, second])
    spec = run_flow.RunSpec(
        run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        backend_id=uuid.uuid4(),
        workdir=Path("/tmp/does-not-matter"),
        in_place=False,
        workflow_url="https://example.invalid/wf.git",
        configfile=None,
        snakemake_args=None,
        pull=None,
        keep=[],
    )

    text, offset = run_flow._drain(backend, spec, "console", 0)

    assert text == first + second
    assert backend.calls == 2
    assert offset == len(first.encode("utf-8")) + len(second.encode("utf-8"))


# --- adoption: resuming a run whose original flow died ------------------------


def _running_run(
    db: Session, project: Project, backend: ComputeBackendRow, **kwargs: object
) -> Run:
    """A RUNNING row with no flow run behind it, as a dead worker leaves one."""
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        backend_id=backend.id,
        workflow=kwargs.pop("workflow", WORKFLOW_URL),
        status=RunStatus.RUNNING,
        **kwargs,
    )
    db.add(run)
    db.commit()
    return run


def _adopt(run: Run):
    from prefect.flow_engine import run_flow as _run_flow

    parameters = {"run_id": run.id}
    flow_run = new_flow_run(run_flow.adopt_run_flow, parameters=parameters)
    return _run_flow(run_flow.adopt_run_flow, flow_run=flow_run, parameters=parameters)


def test_adoption_of_live_job_resumes_console_from_log_size_and_events_from_zero(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _running_run(db, project, backend_row)
    already_copied = "already-copied\n"
    storage.append_console(run.id, already_copied)
    fake = FakeComputeBackend(
        statuses=[
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ],
        console=["fresh-tail\n", ""],
        events=['{"event": "progress", "done": 1, "total": 1}\n', ""],
    )
    install_fake_backend(monkeypatch, fake)

    _adopt(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.exit_code == 0

    # The console copy resumes where the app-side log ends; the event log
    # replays in full from 0.
    console_offsets = [
        offset for stream, offset in fake.tail_calls if stream == "console"
    ]
    events_offsets = [
        offset for stream, offset in fake.tail_calls if stream == "events"
    ]
    assert console_offsets[0] == len(already_copied.encode())
    assert events_offsets[0] == 0

    log_text = storage.read_console_tail(run.id, 1 << 20)
    assert log_text == "already-copied\nfresh-tail\n"
    assert fake.created == []


def test_adoption_replaying_already_applied_events_leaves_no_duplicate_job_rows(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.services.runs.record import apply_events
    from runner.events import parse_events

    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _running_run(db, project, backend_row)
    event_text = (
        '{"event": "job_info", "jobid": 1, "rule": "solve"}\n'
        '{"event": "job_started", "jobs": [1], "ts": "2025-01-01T10:00:00+00:00"}\n'
        '{"event": "job_finished", "jobid": 1, "ts": "2025-01-01T10:00:05+00:00"}\n'
    )
    with new_session() as seed:
        row = seed.get(Run, run.id)
        apply_events(seed, row, parse_events(event_text))
        seed.commit()

    fake = FakeComputeBackend(
        statuses=[JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        events=[event_text],
    )
    install_fake_backend(monkeypatch, fake)

    _adopt(run)

    db.expire_all()
    jobs = job_rows(db, run.id)
    assert len(jobs) == 1
    assert jobs[0].status is RunJobStatus.COMPLETED
    assert db.get(Run, run.id).status is RunStatus.COMPLETED
    assert db.get(Run, run.id).telemetry_missing is False


def test_adoption_of_already_exited_job_finalizes_normally(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _running_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=1)]
    )
    install_fake_backend(monkeypatch, fake)

    with pytest.raises(run_flow.WorkflowFailedError):
        _adopt(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.exit_code == 1
    assert row.status_reason == REASON_NONZERO_EXIT.format(code=1)
    assert row.completed_at is not None


def test_adoption_of_unknown_job_marks_row_crashed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _running_run(db, project, backend_row)
    fake = FakeComputeBackend([JobNotFoundError(404, "gone")])
    install_fake_backend(monkeypatch, fake)

    with pytest.raises(run_flow.WorkflowFailedError):
        _adopt(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CRASHED
    assert row.status_reason == REASON_JOB_UNKNOWN


def test_adoption_fires_the_callback_exactly_once(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _running_run(
        db, project, backend_row, callback_url="http://listener.invalid/hook"
    )
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        run_flow,
        "send_pending",
        lambda p: (
            p is not None and calls.append((p.payload["run_id"], p.payload["status"]))
        ),
    )

    _adopt(run)

    assert calls == [(str(run.id), RunStatus.COMPLETED.value)]


def test_adoption_of_a_cancelled_local_run_in_server_mode_stops_the_job_once(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In server mode the API skips the local sentinel's stop, so the flow's
    monitor is the only thing that ends the job."""
    monkeypatch.setattr(settings_module.settings, "mode", "server")
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    backend_row.type = BackendType.LOCAL
    db.commit()
    run = _running_run(db, project, backend_row)
    fake = _CancelsThenReports(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=143),
        ],
        run.id,
        [],
    )
    install_fake_backend(monkeypatch, fake)

    _adopt(run)

    assert fake.cancelled == [str(run.id)]
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED


def test_adoption_pre_monitor_failure_crashes_without_cancel_or_terminal_write(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure before `_monitor_within_lease` ever starts — here
    `renew_lease` itself raising — must not best-effort-cancel a job the
    reconciler's probe just proved alive, and must not force the row
    terminal: the flow run crashes bare, the row is left exactly as it was,
    and its now-stale heartbeat is what brings the next reconcile pass back
    to re-probe and re-dispatch adoption."""
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _running_run(db, project, backend_row)
    run.concurrency_lease_id = uuid.uuid4()
    db.commit()

    def _boom(_lease_id: uuid.UUID) -> bool:
        msg = "renew blew up"
        raise RuntimeError(msg)

    monkeypatch.setattr(run_flow, "renew_lease", _boom)

    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)

    with pytest.raises(RuntimeError, match="renew blew up"):
        _adopt(run)

    assert fake.cancelled == []
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.RUNNING
    assert row.completed_at is None


# --- transient tail errors mid-monitor -----------------------------------


def test_transient_tail_error_mid_monitor_keeps_polling_no_fail_no_cancel(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transient error tailing console must not fail the run or cancel a
    healthy job: it counts toward the same threshold as a status blip, bumps
    the heartbeat, and the tick is retried."""
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        statuses=[JobStatusResponse(job_id="x", state="running")] * 5
        + [JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        console=[ComputeError(503, "tail backend down"), "after-retry\n"],
    )
    install_fake_backend(monkeypatch, fake)

    _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.heartbeat_at is not None
    assert fake.cancelled == []
    log_text = storage.read_console_tail(run.id, 1 << 20)
    assert "after-retry\n" in log_text


def test_transient_tail_error_on_the_exited_tick_retries_not_abandons(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transient error draining the *final* (already-exited) tick must be
    retried rather than treated as a failure: the row still ends COMPLETED
    with the whole log, not a truncated one."""
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        statuses=[JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        console=[ComputeError(503, "tail backend down"), "the-full-line\n"],
    )
    install_fake_backend(monkeypatch, fake)

    _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert fake.cancelled == []
    log_text = storage.read_console_tail(run.id, 1 << 20)
    assert log_text == "the-full-line\n"


# --- concurrency lease: persistence, blocking, and adoption takeover ---------


class _LeaseObservingFake(FakeComputeBackend):
    """Records the row's `concurrency_lease_id` as seen the moment `create`
    is called, so a test can prove the lease already landed on the row
    before the job itself is ever launched."""

    def __init__(
        self, statuses: list[JobStatusResponse | Exception], run_id: uuid.UUID
    ) -> None:
        super().__init__(statuses)
        self._run_id = run_id
        self.seen_lease_ids: list[uuid.UUID | None] = []

    def create(self, job_id: str, spec: object, keep: list[str]) -> JobStatusResponse:
        with new_session() as db:
            row = db.get(Run, self._run_id)
            self.seen_lease_ids.append(row.concurrency_lease_id)
        return super().create(job_id, spec, keep)  # type: ignore[arg-type]


def test_fresh_run_persists_lease_before_launch_and_clears_it_on_success(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = _LeaseObservingFake(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)], run.id
    )
    install_fake_backend(monkeypatch, fake)

    _execute(run)

    assert len(fake.seen_lease_ids) == 1
    assert fake.seen_lease_ids[0] is not None

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.concurrency_lease_id is None


def test_fresh_run_lease_is_cleared_after_a_failure(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=1)]
    )
    install_fake_backend(monkeypatch, fake)

    with pytest.raises(run_flow.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.concurrency_lease_id is None


def test_fresh_run_lease_is_cleared_after_prefect_cancellation(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = _CancellingFake(cancel_after=1)
    install_fake_backend(monkeypatch, fake)

    previous = signal.signal(signal.SIGTERM, lambda *_: None)
    try:
        with pytest.raises(TerminationSignal):
            _execute(run)
    finally:
        signal.signal(signal.SIGTERM, previous)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.concurrency_lease_id is None


def test_held_slots_clears_lease_id_before_releasing_the_lease(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row's `concurrency_lease_id` must read `None` by the time the
    lease itself is released: releasing first would free the project lock
    for a second run to take while this row still claims a lease that is
    already gone."""
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)

    observed: list[uuid.UUID | None] = []
    real_release = limits_module.release_lease

    def _spy_release(lease_id: uuid.UUID) -> None:
        with new_session() as peek:
            observed.append(peek.get(Run, run.id).concurrency_lease_id)
        real_release(lease_id)

    monkeypatch.setattr(limits_module, "release_lease", _spy_release)

    _execute(run)

    assert observed == [None]


def test_write_lease_id_failure_releases_the_lease_without_entering_hold_lease(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `_write_lease_id` failure releases the just-acquired lease rather
    than leaving it held until `LEASE_SECONDS` lapses, never enters
    `hold_lease` at all, and lets the original error propagate."""
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)

    class _WriteFailedError(RuntimeError):
        pass

    def _fake_write_lease_id(_run_id: uuid.UUID, _lease_id: uuid.UUID) -> None:
        raise _WriteFailedError("write failed")

    monkeypatch.setattr(run_flow, "_write_lease_id", _fake_write_lease_id)

    release_calls: list[uuid.UUID] = []
    real_release = run_flow.release_lease

    def _spy_release(lease_id: uuid.UUID) -> None:
        release_calls.append(lease_id)
        real_release(lease_id)

    monkeypatch.setattr(run_flow, "release_lease", _spy_release)

    hold_calls: list[uuid.UUID] = []
    real_hold = run_flow.hold_lease

    @contextmanager
    def _spy_hold(lease_id: uuid.UUID):
        hold_calls.append(lease_id)
        with real_hold(lease_id):
            yield

    monkeypatch.setattr(run_flow, "hold_lease", _spy_hold)

    with pytest.raises(_WriteFailedError):
        _execute(run)

    assert len(release_calls) == 1
    assert hold_calls == []


def test_best_effort_cancel_runs_before_the_lease_is_released(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second run blocked on this project's lease must never wake to find
    the backend still reporting the cancelled job as live: the best-effort
    cancel (which blocks until the backend confirms the job terminal) has to
    complete before `_held_slots` releases the lease, never after."""
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = _CancellingFake(cancel_after=1)
    install_fake_backend(monkeypatch, fake)

    call_order: list[str] = []
    real_release = limits_module.release_lease

    def _spy_release(lease_id: uuid.UUID) -> None:
        call_order.append("release_lease")
        real_release(lease_id)

    monkeypatch.setattr(limits_module, "release_lease", _spy_release)

    real_cancel = fake.cancel

    def _spy_cancel(job_id: str, workdir: str) -> JobStatusResponse:
        call_order.append("cancel")
        return real_cancel(job_id, workdir)

    monkeypatch.setattr(fake, "cancel", _spy_cancel)

    previous = signal.signal(signal.SIGTERM, lambda *_: None)
    try:
        with pytest.raises(TerminationSignal):
            _execute(run)
    finally:
        signal.signal(signal.SIGTERM, previous)

    # The in-lease cancel lands first; the outer one after is a harmless repeat.
    assert call_order[:2] == ["cancel", "release_lease"]


def test_best_effort_cancel_runs_before_collect_and_both_before_release(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = _CancellingFake(cancel_after=1)
    install_fake_backend(monkeypatch, fake)

    call_order: list[str] = []
    real_release = limits_module.release_lease

    def _spy_release(lease_id: uuid.UUID) -> None:
        call_order.append("release_lease")
        real_release(lease_id)

    monkeypatch.setattr(limits_module, "release_lease", _spy_release)
    real_cancel = fake.cancel
    real_collect = fake.collect

    def _spy_cancel(job_id: str, workdir: str) -> JobStatusResponse:
        call_order.append("cancel")
        return real_cancel(job_id, workdir)

    def _spy_collect(
        job_id: str, workdir: str, pull: list[str] | None
    ) -> CollectResult:
        call_order.append("collect")
        return real_collect(job_id, workdir, pull)

    monkeypatch.setattr(fake, "cancel", _spy_cancel)
    monkeypatch.setattr(fake, "collect", _spy_collect)

    previous = signal.signal(signal.SIGTERM, lambda *_: None)
    try:
        with pytest.raises(TerminationSignal):
            _execute(run)
    finally:
        signal.signal(signal.SIGTERM, previous)

    assert call_order[:3] == ["cancel", "collect", "release_lease"]


def _run_in_thread(target: object) -> tuple[threading.Thread, list[BaseException]]:
    errors: list[BaseException] = []

    def _body() -> None:
        try:
            target()  # type: ignore[operator]
        except BaseException as exc:  # noqa: BLE001 handed to the test thread via `errors`
            errors.append(exc)

    thread = threading.Thread(target=_body, daemon=True)
    thread.start()
    return thread, errors


def _assert_second_run_waits_for_pull(
    db: Session,
    fake: BlockingCollectBackend,
    first: Run,
    second: Run,
    first_body: object,
) -> None:
    """Drive `first_body` into a blocked `collect`, start `second` on the same
    project, and prove `second` only launches once the pull has returned."""
    first_thread, first_errors = _run_in_thread(first_body)
    assert fake.collect_entered.wait(timeout=30)
    created_before = len(fake.created)

    second_thread, second_errors = _run_in_thread(lambda: _execute(second))
    time.sleep(1.5)

    db.expire_all()
    assert db.get(Run, second.id).status is RunStatus.QUEUED
    assert len(fake.created) == created_before

    fake.release_collect.set()
    first_thread.join(timeout=30)
    second_thread.join(timeout=30)
    assert not first_thread.is_alive()
    assert not second_thread.is_alive()
    assert first_errors == []
    assert second_errors == []

    db.expire_all()
    assert db.get(Run, first.id).status is RunStatus.COMPLETED
    assert db.get(Run, second.id).status is RunStatus.COMPLETED
    assert len(fake.created) == created_before + 1


def test_second_run_on_the_project_stays_queued_until_the_pull_returns(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits_module, "ACQUIRE_ATTEMPT_SECONDS", 0.05)
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    first = _queued_run(db, project, backend_row)
    second = _queued_run(db, project, backend_row)
    fake = BlockingCollectBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)

    _assert_second_run_waits_for_pull(db, fake, first, second, lambda: _execute(first))


def test_second_run_stays_queued_until_an_adopted_runs_pull_returns(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits_module, "ACQUIRE_ATTEMPT_SECONDS", 0.05)
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    adopted = _running_run(db, project, backend_row)
    second = _queued_run(db, project, backend_row)
    fake = BlockingCollectBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)

    _assert_second_run_waits_for_pull(
        db, fake, adopted, second, lambda: _adopt(adopted)
    )


def test_fresh_run_blocked_in_acquisition_bumps_heartbeat_and_stays_queued(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)

    real_acquire = run_flow.acquire_run_slots
    statuses_during_wait: list[RunStatus] = []

    def _fake_acquire(project_id: uuid.UUID, *, vm: bool, on_wait: object) -> uuid.UUID:
        for _ in range(2):
            with new_session() as peek:
                statuses_during_wait.append(peek.get(Run, run.id).status)
            on_wait()  # type: ignore[operator]
        return real_acquire(project_id, vm=vm, on_wait=on_wait)  # type: ignore[arg-type]

    monkeypatch.setattr(run_flow, "acquire_run_slots", _fake_acquire)

    bump_calls: list[uuid.UUID] = []
    real_bump = run_flow.bump_heartbeat

    def _spy_bump(run_id: uuid.UUID) -> None:
        bump_calls.append(run_id)
        real_bump(run_id)

    monkeypatch.setattr(run_flow, "bump_heartbeat", _spy_bump)

    _execute(run)

    assert statuses_during_wait == [RunStatus.QUEUED, RunStatus.QUEUED]
    # One bump at flow start, plus one for each on_wait call above.
    assert bump_calls.count(run.id) == 3

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED


def test_adoption_with_a_live_stored_lease_renews_and_holds_it(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _running_run(db, project, backend_row)

    asyncio.run(limits_module.ensure_run_limits(project_id=project.id))
    lease_id = limits_module.acquire_run_slots(
        project.id, vm=False, on_wait=lambda: None
    )
    run.concurrency_lease_id = lease_id
    db.commit()

    acquire_calls: list[uuid.UUID] = []
    real_acquire = run_flow.acquire_run_slots

    def _spy_acquire(project_id: uuid.UUID, **kwargs: object) -> uuid.UUID:
        acquire_calls.append(project_id)
        return real_acquire(project_id, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(run_flow, "acquire_run_slots", _spy_acquire)

    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)

    _adopt(run)

    assert acquire_calls == []
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.concurrency_lease_id is None
    # Released at the end: Prefect no longer has any record of it.
    assert limits_module.renew_lease(lease_id) is False


def test_adoption_with_an_expired_lease_falls_back_and_logs(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _running_run(db, project, backend_row)
    asyncio.run(limits_module.ensure_run_limits(project_id=project.id))
    # Never actually acquired, so Prefect has no record of it: renew_lease
    # reports it gone, forcing the fallback.
    run.concurrency_lease_id = uuid.uuid4()
    db.commit()

    acquire_calls: list[uuid.UUID] = []
    real_acquire = run_flow.acquire_run_slots

    def _spy_acquire(project_id: uuid.UUID, **kwargs: object) -> uuid.UUID:
        acquire_calls.append(project_id)
        return real_acquire(project_id, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(run_flow, "acquire_run_slots", _spy_acquire)

    # The flow's own `configure_logging` call replaces the root handler
    # (`force=True`), which would otherwise drop caplog's own handler too;
    # spying on the logger call directly sidesteps that.
    warning_calls: list[tuple[object, ...]] = []
    real_warning = run_flow.logger.warning

    def _spy_warning(*args: object, **kwargs: object) -> None:
        warning_calls.append(args)
        real_warning(*args, **kwargs)

    monkeypatch.setattr(run_flow.logger, "warning", _spy_warning)

    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)

    _adopt(run)

    assert acquire_calls == [project.id]
    assert any(run.id in args for args in warning_calls)
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.concurrency_lease_id is None


def test_adoption_with_a_microvm_backend_falls_back_holding_a_vm_slot(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _running_run(db, project, backend_row)
    asyncio.run(limits_module.ensure_run_limits(slots=1, project_id=project.id))
    # No stored lease at all: forces the fallback path, this time vm=True.

    acquire_kwargs: list[dict[str, object]] = []
    real_acquire = run_flow.acquire_run_slots

    def _spy_acquire(project_id: uuid.UUID, *, vm: bool, on_wait: object) -> uuid.UUID:
        acquire_kwargs.append({"project_id": project_id, "vm": vm})
        return real_acquire(project_id, vm=vm, on_wait=on_wait)  # type: ignore[arg-type]

    monkeypatch.setattr(run_flow, "acquire_run_slots", _spy_acquire)

    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        health_response=HealthResponse(status="ok", transport=True, runtime="microvm"),
    )
    install_fake_backend(monkeypatch, fake)

    _adopt(run)

    assert acquire_kwargs == [{"project_id": project.id, "vm": True}]
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED


@pytest.mark.parametrize(
    ("health", "slots"),
    [
        (HealthResponse(status="ok", transport=True, runtime="microvm"), 3),
        (
            HealthResponse(status="ok", transport=True, runtime="unsafe-process"),
            None,
        ),
    ],
    ids=["microvm", "unsafe-process"],
)
def test_flow_wires_ensure_run_limits_and_held_slots(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    health: HealthResponse,
    slots: int | None,
) -> None:
    """`_supervise` wires a fresh run to the real `limits` seam through
    `_held_slots`: `ensure_run_limits_sync` upserts with a VM slot count only
    when the backend reports `microvm`, and `_held_slots` is entered exactly
    once for this run's own project, not in adoption mode. The backend's
    `health()` is probed exactly once — `_supervise` resolves `vm` a single
    time and hands it to `_held_slots` rather than each computing its own.
    """
    monkeypatch.setattr(run_flow.settings, "run_vm_slots", 3)
    ensure_calls: list[dict[str, object]] = []
    real_ensure = run_flow.ensure_run_limits_sync

    def _spy_ensure(**kwargs: object) -> None:
        ensure_calls.append(kwargs)
        real_ensure(**kwargs)

    held_calls: list[tuple[uuid.UUID, bool, bool]] = []
    real_held = run_flow._held_slots

    @contextmanager
    def _spy_held(spec: object, *, adoption: bool, vm: bool):
        held_calls.append((spec.project_id, adoption, vm))  # type: ignore[attr-defined]
        with real_held(spec, adoption=adoption, vm=vm):  # type: ignore[arg-type]
            yield

    monkeypatch.setattr(run_flow, "ensure_run_limits_sync", _spy_ensure)
    monkeypatch.setattr(run_flow, "_held_slots", _spy_held)

    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        health_response=health,
    )
    install_fake_backend(monkeypatch, fake)
    run = _queued_run(db, project, backend_row)

    _execute(run)

    assert ensure_calls == [{"slots": slots, "project_id": project.id}]
    assert held_calls == [(project.id, False, slots is not None)]
    assert fake.health_calls == 1


def test_evidence_events_skip_the_hub_log_read_and_carry_the_cause(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    failed = evidence.job_error_event(
        1,
        external_jobid="5346061",
        sections=[("scheduler-log", "logs/s.out", evidence.SCHEDULER_LOG_ZENODO_504)],
        sacct=None,
    )
    events = "".join(
        json.dumps(e) + "\n"
        for e in ({"event": "job_info", "jobid": 1, "rule": "solve"}, failed)
    )
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=1)],
        events=[events],
    )
    fake.workdir_files["logs/solve.log"] = "should stay unread"
    install_fake_backend(monkeypatch, fake)
    reads: list[str] = []
    original = fake.read_workdir_tail

    def spy(workdir, path, limit):
        reads.append(path)
        return original(workdir, path, limit)

    monkeypatch.setattr(fake, "read_workdir_tail", spy)

    with pytest.raises(run_flow.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    (job,) = job_rows(db, run.id)
    assert reads == []
    assert job.cause == evidence.ZENODO_CAUSE
    assert job.cause_class == RunJobCauseClass.EXTERNAL_TRANSIENT
