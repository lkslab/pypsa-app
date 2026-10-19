"""Tests for the run job body (`tasks/run_job.py`), scripted end to end.

`execute_run` is driven directly against the per-test SQLite database, with
`FakeComputeBackend` (`tests/helpers/compute.py`) patched onto both
`run_job.compute_backend_for` and `backend_registry.compute_backend_for`. The real
`LocalComputeBackend` cases live in `test_local_runs.py`.
"""

from __future__ import annotations

import time
import uuid
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Job,
    Project,
    Run,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
    utcnow,
)
from pypsa_app.backend.services.runs import control, storage
from pypsa_app.backend.services.runs.compute import (
    CollectResult,
    ComputeBusyError,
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
    REASON_SUBMIT_FAILED,
    REASON_TIMED_OUT,
    transition,
)
from pypsa_app.backend.tasks import run_job
from pypsa_app.backend.tasks.run_job import execute_run
from runner.events import SCHEMA_VERSION, JobError
from runner.models import JobStatusResponse, TailResponse
from tests.helpers import evidence
from tests.helpers.compute import (
    FakeComputeBackend,
    install_fake_backend,
)
from tests.helpers.events import (
    TS,
    job_finished,
    job_info,
    job_started,
    jsonl,
    progress,
    workflow_started,
)
from tests.helpers.git import mark_checkout
from tests.helpers.jobs import drain_jobs
from tests.helpers.users import editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

WORKFLOW_URL = "https://example.invalid/workflow.git"


@pytest.fixture
def app(app_factory):
    """A migrated database plus the admin user; no HTTP router needed."""
    return app_factory()


@pytest.fixture(autouse=True)
def _fast_monitor(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never actually sleep between monitor ticks."""
    monkeypatch.setattr(run_job, "MONITOR_INTERVAL", 0.0)
    monkeypatch.setattr(run_job, "LAUNCH_RETRY_SECONDS", 0.0)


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
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        backend_id=backend.id,
        workflow=kwargs.pop("workflow", WORKFLOW_URL),
        status=RunStatus.QUEUED,
        **kwargs,
    )
    db.add(run)
    jobs.enqueue(db, "run", run.id, group_key=f"project:{project.id}")
    db.commit()
    return run


def _execute(run: Run):
    return execute_run(run.id, adoption=False)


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
    event_tick_1 = jsonl(job_info(1), job_started(1))
    event_tick_2 = jsonl(job_finished(1, ts=TS + timedelta(seconds=5)), progress(1, 1))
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


def _run_with_events(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    events: list[str],
    *,
    adopt: bool = False,
) -> tuple[Run, FakeComputeBackend]:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = (
        _running_run(db, project, backend_row)
        if adopt
        else _queued_run(db, project, backend_row)
    )
    fake = FakeComputeBackend(
        statuses=[
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ],
        events=events,
    )
    install_fake_backend(monkeypatch, fake)
    if adopt:
        _adopt(run)
    else:
        _execute(run)
    db.expire_all()
    return db.get(Run, run.id), fake


def _events_tail_calls(fake: FakeComputeBackend) -> int:
    return sum(1 for stream, _ in fake.tail_calls if stream == "events")


@pytest.mark.parametrize("adopt", [False, True])
def test_schema_mismatch_stops_telemetry_and_marks_the_run_missing(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    adopt: bool,
) -> None:
    caplog.set_level("WARNING", logger=run_job.logger.name)
    row, fake = _run_with_events(
        db,
        monkeypatch,
        [jsonl(workflow_started(SCHEMA_VERSION + 1), job_info(1)), jsonl(job_info(2))],
        adopt=adopt,
    )

    assert row.status is RunStatus.COMPLETED
    assert row.telemetry_missing is True
    assert job_rows(db, row.id) == []
    assert _events_tail_calls(fake) == 1
    warnings = [r for r in caplog.records if "telemetry stops" in r.getMessage()]
    assert len(warnings) == 1
    assert f"schema version {SCHEMA_VERSION + 1}" in warnings[0].getMessage()


def test_matching_header_keeps_telemetry(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    row, fake = _run_with_events(
        db, monkeypatch, [jsonl(workflow_started(), job_info(1)), jsonl(job_started(1))]
    )

    assert row.telemetry_missing is False
    assert len(job_rows(db, row.id)) == 1
    assert _events_tail_calls(fake) > 1


def test_one_invalid_line_is_skipped_and_the_rest_applied(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("WARNING")
    text = (
        jsonl(job_info(1))
        + '{"event": "job_info", "jobid": "x"}\n'
        + jsonl(job_info(2))
    )
    row, _ = _run_with_events(db, monkeypatch, [text])

    assert row.telemetry_missing is False
    assert len(job_rows(db, row.id)) == 2
    assert any("line 2" in r.getMessage() for r in caplog.records)


def test_exited_nonzero_fails_the_row_and_raises(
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

    with pytest.raises(run_job.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.exit_code == 1
    assert row.status_reason == REASON_NONZERO_EXIT.format(code=1)
    assert row.telemetry_missing is True


def test_failed_job_row_carries_the_rule_log_tail_after_the_run(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    events = jsonl(
        job_info(1),
        JobError(
            ts=TS,
            jobid=1,
            message="Error in rule solve:",
            exception=None,
            traceback=None,
            log=["logs/solve.log"],
            external_jobid=None,
            sections=[],
            sacct=None,
        ),
    )
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=1)],
        events=[events],
    )
    fake.workdir_files["logs/solve.log"] = (
        'Traceback (most recent call last):\n  File "a.py"\nValueError: infeasible\n'
    )
    install_fake_backend(monkeypatch, fake)

    with pytest.raises(run_job.WorkflowFailedError):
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

    with pytest.raises(run_job.WorkflowFailedError):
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

    with pytest.raises(run_job.WorkflowFailedError):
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

    with pytest.raises(run_job.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CRASHED
    assert row.status_reason == REASON_JOB_UNKNOWN
    assert row.telemetry_missing is None


def test_transient_errors_under_threshold_keep_polling(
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


def test_consecutive_transient_errors_past_threshold_marks_row_crashed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_job, "_MAX_CONSECUTIVE_MONITOR_ERRORS", 3)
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

    with pytest.raises(run_job.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CRASHED
    assert row.status_reason == REASON_BACKEND_UNREACHABLE


# --- launch retries -----------------------------------------------------------


def test_create_failing_transiently_twice_then_succeeding_is_retried(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    """No job was ever created, so the cancel this still attempts is a no-op on a real
    backend.

    The run cannot tell a create that raised before the job exists from a launch that
    raised after, so it treats both alike rather than orphan the second.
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
    """A `launch` whose `create()` succeeded but whose later status write raises must
    still cancel the live job.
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

    monkeypatch.setattr(run_job, "apply_backend_status", _boom)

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
        run_job,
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
        run_job,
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
                run = other.get(Run, self._run_id)
                outcome = control.cancel_run(other, editor_access(run.project), run)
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
        run_job, "send_pending", lambda p: p is not None and calls.append(p.payload)
    )

    _execute(run)  # would raise WorkflowFailedError had the flow ended FAILED

    assert calls == []
    assert [c.payload["status"] for c in cancel_callbacks] == ["CANCELLED"]
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.status_reason is None
    assert row.exit_code is None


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
        run_job, "send_pending", lambda p: p is not None and calls.append(p.payload)
    )

    # The row settled FAILED, so the job body raises with it.
    with pytest.raises(run_job.WorkflowFailedError):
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
    monkeypatch.setattr(run_job, "_SETTLED_EXIT_TIMEOUT", 0.2)
    monkeypatch.setattr(run_job, "MONITOR_INTERVAL", 0.05)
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
    monkeypatch.setattr(run_job, "_SETTLED_EXIT_TIMEOUT", 0.2)
    monkeypatch.setattr(run_job, "MONITOR_INTERVAL", 0.05)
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
    assert fake._position < run_job._MAX_CONSECUTIVE_MONITOR_ERRORS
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
        run_job, "send_pending", lambda p: p is not None and calls.append(p.payload)
    )

    _execute(run)

    assert len(fake.created) == 1
    # Repeat cancels are idempotent by design, so only the job matters.
    assert set(fake.cancelled) == {str(run.id)}
    assert calls == []
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED


def test_stop_requested_reads_failing_count_as_not_requested(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _boom() -> None:
        msg = "db blip"
        raise RuntimeError(msg)

    monkeypatch.setattr(run_job, "new_session", _boom)
    run_id = uuid.uuid4()

    assert run_job._stop_requested(run_id) is None
    assert any(
        r.levelname == "WARNING" and r.exc_info and str(run_id) in r.getMessage()
        for r in caplog.records
    )


def _row_at_collect(run_id: uuid.UUID, seen: list[dict[str, object]]) -> None:
    """Snapshot the row (status, completed_at, open job) as `collect` sees it."""
    with new_session() as peek:
        row = peek.get(Run, run_id)
        seen.append(
            {
                "status": row.status,
                "completed_at": row.completed_at,
                "job_open": jobs.open_job(peek, "run", run_id) is not None,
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

    monkeypatch.setattr(run_job, "send_pending", _send)

    _execute(run)

    assert calls == [(str(run.id), RunStatus.COMPLETED.value)]
    assert order == ["collect", "callback"]
    assert seen[0]["status"] is RunStatus.RUNNING
    assert seen[0]["completed_at"] is None
    assert seen[0]["job_open"] is True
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

    monkeypatch.setattr(run_job, "send_pending", _send)

    with pytest.raises(run_job.WorkflowFailedError):
        _execute(run)

    assert order == ["collect", "callback"]
    assert calls == [RunStatus.FAILED.value]
    assert seen[0]["status"] is RunStatus.RUNNING
    assert seen[0]["completed_at"] is None
    assert seen[0]["job_open"] is True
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
        run_job,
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
        run_job,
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
        run_job, "send_pending", lambda p: p is not None and calls.append(p)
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
        run_job,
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
    """A row settled mid-flight keeps its status and reason even though `finalize` still
    pulls and the pull fails.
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
        run_job,
        "send_pending",
        lambda p: p is not None and calls.append(p.payload["status"]),
    )

    with pytest.raises(run_job.WorkflowFailedError):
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

    with pytest.raises(run_job.WorkflowFailedError):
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

    with pytest.raises(run_job.WorkflowFailedError):
        _adopt(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == "pull failed: backend unreachable"


class _StoppingFake(FakeComputeBackend):
    """Raises `WorkerStopping` on the Nth `status` call, as the child's SIGTERM does."""

    def __init__(self, stop_after: int) -> None:
        super().__init__([JobStatusResponse(job_id="x", state="running")])
        self._stop_after = stop_after
        self._calls = 0

    def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        self._calls += 1
        if self._calls >= self._stop_after:
            raise run_job.WorkerStopping
        return super().status(job_id, workdir)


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

    with pytest.raises(run_job.PreparationError):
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
    """A `.tail`-only stub whose chunks are scripted by encoded byte length, so a
    full-limit chunk of multi-byte UTF-8 has fewer characters than `TAIL_LIMIT`.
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
    """A chunk that consumed exactly `TAIL_LIMIT` bytes must not read as a short final
    chunk, or a multi-chunk backlog loses its remainder.
    """
    # Each "é" is 2 UTF-8 bytes, so this is exactly TAIL_LIMIT bytes but only
    # half as many characters.
    first = "é" * (run_job.TAIL_LIMIT // 2)
    second = "tail-remainder"
    backend = _ByteMismatchTailBackend([first, second])
    spec = run_job.RunSpec(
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

    text, offset = run_job._drain(backend, spec, "console", 0)

    assert text == first + second
    assert backend.calls == 2
    assert offset == len(first.encode("utf-8")) + len(second.encode("utf-8"))


# --- adoption: resuming a run whose original worker died ------------------------


def _running_run(
    db: Session, project: Project, backend: ComputeBackendRow, **kwargs: object
) -> Run:
    """A RUNNING row with its job open, as a dead worker leaves one."""
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        backend_id=backend.id,
        workflow=kwargs.pop("workflow", WORKFLOW_URL),
        status=RunStatus.RUNNING,
        **kwargs,
    )
    db.add(run)
    jobs.enqueue(db, "run", run.id, group_key=f"project:{project.id}")
    db.commit()
    return run


def _adopt(run: Run):
    return execute_run(run.id, adoption=True)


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
        events=[jsonl(progress(1, 1)), ""],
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
    event_text = jsonl(
        job_info(1), job_started(1), job_finished(1, ts=TS + timedelta(seconds=5))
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

    with pytest.raises(run_job.WorkflowFailedError):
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

    with pytest.raises(run_job.WorkflowFailedError):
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
        run_job,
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
    """In server mode the API skips the local sentinel's stop, so the run's monitor is
    the only thing that ends the job.
    """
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


# --- transient tail errors mid-monitor -----------------------------------


def test_transient_tail_error_mid_monitor_keeps_polling_no_fail_no_cancel(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transient error tailing console neither fails the run nor cancels a healthy
    job, it counts toward the status-blip threshold and the tick retries.
    """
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
    assert fake.cancelled == []
    log_text = storage.read_console_tail(run.id, 1 << 20)
    assert "after-retry\n" in log_text


def test_transient_tail_error_on_the_exited_tick_retries_not_abandons(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transient error draining the final (already-exited) tick is retried, so the row
    ends COMPLETED with the whole log.
    """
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


# --- a busy exec host: launch polls create -----------------------------------


def test_launch_polls_through_busy_503s_then_launches(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    busy = ComputeBusyError("the exec host has no free slot")
    fake = FakeComputeBackend(
        [busy, busy, JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)
    monkeypatch.setattr(run_job, "BUSY_POLL_SECONDS", 0.01)

    _execute(run)

    assert len(fake.created) == 3
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED


def test_launch_busy_poll_aborts_when_the_row_settles(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)

    class _SettlingBusyBackend(FakeComputeBackend):
        def create(self, job_id, spec, keep):  # type: ignore[no-untyped-def]
            with new_session() as session:
                row = session.get(Run, run.id)
                row.status = RunStatus.CANCELLED
                session.commit()
            return super().create(job_id, spec, keep)

    fake = _SettlingBusyBackend([ComputeBusyError("the exec host has no free slot")])
    install_fake_backend(monkeypatch, fake)
    monkeypatch.setattr(run_job, "BUSY_POLL_SECONDS", 0.01)

    _execute(run)

    assert len(fake.created) == 1
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED


@pytest.mark.parametrize("status_code", [502, 503, 504])
def test_launch_does_not_poll_on_a_plain_transient_error(
    db: Session, monkeypatch: pytest.MonkeyPatch, status_code: int
) -> None:
    """Only `ComputeBusyError` polls, any other 502/503/504 takes the launch retry."""
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [
            ComputeError(status_code, "gateway"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ]
    )
    install_fake_backend(monkeypatch, fake)
    slept: list[float] = []
    monkeypatch.setattr(run_job, "BUSY_POLL_SECONDS", 1234.0)
    real_sleep = time.sleep
    monkeypatch.setattr(
        run_job.time,
        "sleep",
        lambda seconds: slept.append(seconds) or real_sleep(0),
    )

    _execute(run)

    assert 1234.0 not in slept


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
    events = jsonl(job_info(1), failed)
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

    with pytest.raises(run_job.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    (job,) = job_rows(db, run.id)
    assert reads == []
    assert job.cause == evidence.ZENODO_CAUSE
    assert job.cause_class == RunJobCauseClass.EXTERNAL_TRANSIENT


# --- the job row: terminal write, cancel flag, worker stop -------------------


def _flag_cancel(run_id: uuid.UUID) -> None:
    with new_session() as other:
        jobs.request_cancel(other, "run", run_id)
        other.commit()


def test_terminal_write_marks_the_job_done(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(db, project, _backend(db))
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)

    _execute(run)

    db.expire_all()
    assert jobs.open_job(db, "run", run.id) is None
    job = db.scalar(select(Job).where(Job.kind == "run", Job.ref_id == run.id))
    assert job is not None
    assert job.done_at is not None


def test_terminal_write_by_transition_closes_the_job_in_the_same_session(
    db: Session,
) -> None:
    project = _project(db)
    run = _queued_run(db, project, _backend(db))

    won = transition(db, run.id, RunStatus.CANCELLED)
    db.commit()

    assert won is not None
    assert jobs.open_job(db, "run", run.id) is None


class _CancelFlagAfterFirstTick(FakeComputeBackend):
    """Sets the job's cancel flag the way the cancel service does, mid-monitor."""

    def __init__(
        self, statuses: list[JobStatusResponse | Exception], run_id: uuid.UUID
    ):
        super().__init__(statuses)
        self._run_id = run_id
        self._flagged = False

    def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        result = super().status(job_id, workdir)
        if not self._flagged:
            self._flagged = True
            _flag_cancel(self._run_id)
        return result


def test_cancel_flag_mid_monitor_stops_the_job_pulls_and_settles_cancelled_once(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(
        db, project, _backend(db), callback_url="http://listener.invalid/hook"
    )
    fake = _CancelFlagAfterFirstTick(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=143),
        ],
        run.id,
    )
    install_fake_backend(monkeypatch, fake)
    calls: list[str] = []
    monkeypatch.setattr(
        run_job,
        "send_pending",
        lambda p: p is not None and calls.append(p.payload["status"]),
    )

    settled = _execute(run)

    assert settled is RunStatus.CANCELLED
    assert calls == ["CANCELLED"]
    assert fake.cancelled == [str(run.id)]
    assert len(fake.collected) == 1
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.exit_code is None
    assert row.telemetry_missing is None
    assert jobs.open_job(db, "run", run.id) is None


def test_cancel_flag_during_the_busy_poll_settles_cancelled_without_stop_or_pull(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(db, project, _backend(db))

    class _FlagsOnBusy(FakeComputeBackend):
        def create(self, job_id, spec, keep):  # type: ignore[no-untyped-def]
            _flag_cancel(run.id)
            return super().create(job_id, spec, keep)

    fake = _FlagsOnBusy([ComputeBusyError("the exec host has no free slot")])
    install_fake_backend(monkeypatch, fake)
    monkeypatch.setattr(run_job, "BUSY_POLL_SECONDS", 0.01)

    settled = _execute(run)

    assert settled is RunStatus.CANCELLED
    assert len(fake.created) == 1
    assert fake.cancelled == []
    assert fake.collected == []
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED
    assert jobs.open_job(db, "run", run.id) is None


def test_cancel_flag_between_claim_and_launch_settles_cancelled_creating_nothing(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(
        db, project, _backend(db), callback_url="http://listener.invalid/hook"
    )
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(monkeypatch, fake)
    calls: list[str] = []
    monkeypatch.setattr(
        run_job,
        "send_pending",
        lambda p: p is not None and calls.append(p.payload["status"]),
    )
    _flag_cancel(run.id)

    settled = _execute(run)

    assert settled is RunStatus.CANCELLED
    assert calls == ["CANCELLED"]
    assert fake.created == []
    assert fake.cancelled == []
    assert fake.collected == []
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED
    assert jobs.open_job(db, "run", run.id) is None


def _assert_untouched_after_worker_stopping(
    db: Session,
    run: Run,
    fake: FakeComputeBackend,
    calls: list[object],
    status: RunStatus,
) -> None:
    assert fake.cancelled == []
    assert fake.collected == []
    assert calls == []
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is status
    assert row.completed_at is None
    job = jobs.open_job(db, "run", run.id)
    assert job is not None
    assert job.cancel_requested is False


def test_worker_stopping_during_create_leaves_the_row_and_job_untouched(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(
        db, project, _backend(db), callback_url="http://listener.invalid/hook"
    )

    class _StopsOnCreate(FakeComputeBackend):
        def create(self, job_id, spec, keep):  # type: ignore[no-untyped-def]
            raise run_job.WorkerStopping

    fake = _StopsOnCreate()
    install_fake_backend(monkeypatch, fake)
    calls: list[object] = []
    monkeypatch.setattr(run_job, "send_pending", calls.append)

    with pytest.raises(run_job.WorkerStopping):
        _execute(run)

    _assert_untouched_after_worker_stopping(db, run, fake, calls, RunStatus.QUEUED)


def test_worker_stopping_during_the_busy_poll_sleep_leaves_the_row_and_job_untouched(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(
        db, project, _backend(db), callback_url="http://listener.invalid/hook"
    )
    fake = FakeComputeBackend([ComputeBusyError("the exec host has no free slot")])
    install_fake_backend(monkeypatch, fake)
    calls: list[object] = []
    monkeypatch.setattr(run_job, "send_pending", calls.append)

    def _stop(_seconds: float) -> None:
        raise run_job.WorkerStopping

    monkeypatch.setattr(run_job.time, "sleep", _stop)

    with pytest.raises(run_job.WorkerStopping):
        _execute(run)

    _assert_untouched_after_worker_stopping(db, run, fake, calls, RunStatus.QUEUED)


def test_worker_stopping_during_collect_leaves_the_run_running_and_the_job_live(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(
        db, project, _backend(db), callback_url="http://listener.invalid/hook"
    )
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )

    def _stop() -> None:
        raise run_job.WorkerStopping

    fake.on_collect = _stop
    install_fake_backend(monkeypatch, fake)
    calls: list[object] = []
    monkeypatch.setattr(run_job, "send_pending", calls.append)

    with pytest.raises(run_job.WorkerStopping):
        _execute(run)

    assert len(fake.collected) == 1
    assert fake.cancelled == []
    assert calls == []
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.RUNNING
    assert row.completed_at is None
    assert jobs.open_job(db, "run", run.id) is not None


def test_keyboard_interrupt_mid_monitor_settles_cancelled_cancelling_before_the_pull(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(db, project, _backend(db))
    order: list[str] = []

    class _Interrupted(_StoppingFake):
        def status(self, job_id, workdir):  # type: ignore[no-untyped-def]
            try:
                return super().status(job_id, workdir)
            except run_job.WorkerStopping:
                raise KeyboardInterrupt from None

        def cancel(self, job_id, workdir):  # type: ignore[no-untyped-def]
            order.append("cancel")
            return super().cancel(job_id, workdir)

        def collect(self, job_id, workdir, pull):  # type: ignore[no-untyped-def]
            order.append("collect")
            return super().collect(job_id, workdir, pull)

    install_fake_backend(monkeypatch, _Interrupted(stop_after=3))

    with pytest.raises(KeyboardInterrupt):
        _execute(run)

    assert order == ["cancel", "collect"]
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED
    assert jobs.open_job(db, "run", run.id) is None


def test_worker_stopping_mid_monitor_writes_nothing_and_leaves_the_job_live(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(
        db, project, _backend(db), callback_url="http://listener.invalid/hook"
    )
    fake = _StoppingFake(stop_after=3)
    install_fake_backend(monkeypatch, fake)
    calls: list[object] = []
    monkeypatch.setattr(run_job, "send_pending", calls.append)

    with pytest.raises(run_job.WorkerStopping):
        _execute(run)

    assert fake.cancelled == []
    assert fake.collected == []
    assert calls == []
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.RUNNING
    assert row.completed_at is None
    job = jobs.open_job(db, "run", run.id)
    assert job is not None
    assert job.cancel_requested is False


def test_a_fourth_transient_launch_failure_settles_failed_submit_failed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(db, project, _backend(db))
    fake = FakeComputeBackend([ComputeError(503, "backend restarting")])
    install_fake_backend(monkeypatch, fake)

    with pytest.raises(ComputeError):
        _execute(run)

    assert len(fake.created) == run_job.LAUNCH_ATTEMPTS + 1
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_SUBMIT_FAILED
    assert jobs.open_job(db, "run", run.id) is None


def test_drain_jobs_runs_a_queued_run_job_to_completion(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(db, project, _backend(db))
    install_fake_backend(
        monkeypatch,
        FakeComputeBackend(
            [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
        ),
    )

    assert drain_jobs(kinds=("run",)) == 1

    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED
