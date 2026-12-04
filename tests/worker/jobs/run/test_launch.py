"""Run job launch: happy path, terminal outcomes, retries, transient tail errors."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import (
    ConflictError,
    DomainError,
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    Run,
    RunJobStatus,
    RunStatus,
)
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.services.runs.record import job_rows
from pypsa_app.backend.services.runs.status import (
    REASON_BACKEND_UNREACHABLE,
    REASON_JOB_UNKNOWN,
    REASON_NONZERO_EXIT,
    REASON_PROCESS_DIED,
    REASON_SUBMIT_FAILED,
)
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.worker.jobs import run as run_job
from runner.events import SCHEMA_VERSION, JobError
from runner.models import JobStatusResponse
from tests.support.events import (
    TS,
    job_finished,
    job_info,
    job_started,
    jsonl,
    progress,
    workflow_started,
)
from tests.support.fakes.compute import (
    FakeComputeBackend,
    install_fake_backend,
)
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

from tests.worker.jobs.run.helpers import (
    _adopt,
    _backend,
    _execute,
    _make_clone_dir,
    _project,
    _queued_run,
    _running_run,
)

# --- happy path -------------------------------------------------------------


async def test_walks_queued_running_completed_with_console_and_job_rows(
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
    install_fake_backend(fake)

    await _execute(run)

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


def _one_shot_fake() -> FakeComputeBackend:
    return FakeComputeBackend(
        statuses=[JobStatusResponse(job_id="x", state="exited", exit_code=0)],
    )


def _enable_tokens(host: str) -> None:
    settings_override(
        mode="server",
        database_url="postgresql://u:p@db/app",
        redis_url="redis://cache:6379/0",
        base_url=f"https://{host}",
        store_bucket_endpoint="http://garage:3900",
        store_bucket_name="pypsa",
        store_bucket_access_key_id="key",
        store_bucket_secret_access_key="secret",
    )


async def test_mints_one_token_and_stores_only_its_hash(db: Session) -> None:
    _enable_tokens("app.example")
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(db, project, _backend(db))
    fake = _one_shot_fake()
    install_fake_backend(fake)

    await _execute(run)

    spec = fake.created[0][1]
    assert spec.store_host == "app.example"
    assert spec.store_token
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.store_token_hash == hashlib.sha256(spec.store_token.encode()).hexdigest()


async def test_a_row_that_already_has_a_hash_is_not_re_minted(db: Session) -> None:
    _enable_tokens("app.example")
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(db, project, _backend(db), store_token_hash="a" * 64)
    fake = _one_shot_fake()
    install_fake_backend(fake)

    await _execute(run)

    assert fake.created[0][1].store_token is None
    db.expire_all()
    assert db.get(Run, run.id).store_token_hash == "a" * 64


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
async def test_no_token_when_tokens_are_disabled_but_the_upstream_host_is_passed(
    db: Session,
) -> None:
    settings_override(upstream_url="https://hosted.example")
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(db, project, _backend(db))
    fake = _one_shot_fake()
    install_fake_backend(fake)

    await _execute(run)

    spec = fake.created[0][1]
    assert spec.store_host == "hosted.example"
    assert spec.store_token is None
    db.expire_all()
    assert db.get(Run, run.id).store_token_hash is None


# --- terminal outcomes --------------------------------------------------------


async def test_exit_zero_with_no_events_is_completed_but_flagged_telemetry_missing(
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
    install_fake_backend(fake)

    await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.telemetry_missing is True


async def _run_with_events(
    db: Session,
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
    install_fake_backend(fake)
    if adopt:
        await _adopt(run)
    else:
        await _execute(run)
    db.expire_all()
    return db.get(Run, run.id), fake


def _events_tail_calls(fake: FakeComputeBackend) -> int:
    return sum(1 for stream, _ in fake.tail_calls if stream == "events")


@pytest.mark.parametrize("adopt", [False, True])
async def test_schema_mismatch_stops_telemetry_and_marks_the_run_missing(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    adopt: bool,
) -> None:
    caplog.set_level("WARNING", logger=run_job.logger.name)
    row, fake = await _run_with_events(
        db,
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


async def test_matching_header_keeps_telemetry(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    row, fake = await _run_with_events(
        db, [jsonl(workflow_started(), job_info(1)), jsonl(job_started(1))]
    )

    assert row.telemetry_missing is False
    assert len(job_rows(db, row.id)) == 1
    assert _events_tail_calls(fake) > 1


async def test_one_invalid_line_is_skipped_and_the_rest_applied(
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
    row, _ = await _run_with_events(db, [text])

    assert row.telemetry_missing is False
    assert len(job_rows(db, row.id)) == 2
    assert any("line 2" in r.getMessage() for r in caplog.records)


async def test_exited_nonzero_fails_the_row_and_raises(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=1)]
    )
    install_fake_backend(fake)

    with pytest.raises(run_job.WorkflowFailedError):
        await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.exit_code == 1
    assert row.status_reason == REASON_NONZERO_EXIT.format(code=1)
    assert row.telemetry_missing is True


async def test_failed_job_row_carries_the_rule_log_tail_after_the_run(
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
    install_fake_backend(fake)

    with pytest.raises(run_job.WorkflowFailedError):
        await _execute(run)

    db.expire_all()
    (job,) = job_rows(db, run.id)
    assert "== tail of logs/solve.log" in job.traceback
    assert job.error_message == "ValueError: infeasible\nError in rule solve:"


async def test_exited_nonzero_with_a_control_file_reason_uses_it(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=1, reason="x")]
    )
    install_fake_backend(fake)

    with pytest.raises(run_job.WorkflowFailedError):
        await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.exit_code == 1
    assert row.status_reason == "x"


async def test_exited_zero_ignores_a_control_file_reason(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0, reason="x")]
    )
    install_fake_backend(fake)

    await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.status_reason is None


@pytest.mark.parametrize("kind", [ConflictError, UnprocessableError])
async def test_launch_refusal_detail_becomes_the_reason_without_a_retry(
    db: Session, kind: type[DomainError]
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend([kind("profile missing")])
    install_fake_backend(fake)

    with pytest.raises(kind):
        await _execute(run)

    assert len(fake.created) == 1
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == "profile missing"


async def test_exited_without_exit_code_fails_process_died(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=None)]
    )
    install_fake_backend(fake)

    with pytest.raises(run_job.WorkflowFailedError):
        await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_PROCESS_DIED


async def test_job_not_found_mid_monitor_marks_row_crashed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [
            JobStatusResponse(job_id="x", state="running"),
            NotFoundError("gone"),
        ]
    )
    install_fake_backend(fake)

    with pytest.raises(run_job.WorkflowFailedError):
        await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CRASHED
    assert row.status_reason == REASON_JOB_UNKNOWN
    assert row.telemetry_missing is None


async def test_transient_errors_under_threshold_keep_polling(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [
            JobStatusResponse(job_id="x", state="running"),
            UnavailableError("backend restarting"),
            UnavailableError("backend restarting"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ]
    )
    install_fake_backend(fake)

    await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED


async def test_consecutive_transient_errors_past_threshold_marks_row_crashed(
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
            *([UnavailableError("still down")] * 10),
        ]
    )
    install_fake_backend(fake)

    with pytest.raises(run_job.WorkflowFailedError):
        await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CRASHED
    assert row.status_reason == REASON_BACKEND_UNREACHABLE


# --- launch retries -----------------------------------------------------------


async def test_create_failing_transiently_twice_then_succeeding_is_retried(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [
            UnavailableError("backend restarting"),
            UnavailableError("backend restarting"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ]
    )
    install_fake_backend(fake)

    await _execute(run)

    assert len(fake.created) == 3
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED


async def test_create_failing_permanently_fails_the_row_and_still_tries_a_cancel(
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
    fake = FakeComputeBackend([UnprocessableError("boom")])
    install_fake_backend(fake)

    with pytest.raises(UnprocessableError):
        await _execute(run)

    assert set(fake.cancelled) == {str(run.id)}
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == "boom"


async def test_launch_db_write_failing_after_create_still_cancels_the_live_job(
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
    install_fake_backend(fake)

    def _boom(*_args: object, **_kwargs: object) -> None:
        msg = "db write blew up"
        raise RuntimeError(msg)

    monkeypatch.setattr(run_job, "apply_backend_status", _boom)

    with pytest.raises(RuntimeError, match="db write blew up"):
        await _execute(run)

    assert len(fake.created) == 1
    assert set(fake.cancelled) == {str(run.id)}
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_SUBMIT_FAILED


# --- transient tail errors mid-monitor -----------------------------------


async def test_transient_tail_error_mid_monitor_keeps_polling_no_fail_no_cancel(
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
        console=[UnavailableError("tail backend down"), "after-retry\n"],
    )
    install_fake_backend(fake)

    await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert fake.cancelled == []
    log_text = storage.read_console_tail(run.id, 1 << 20)
    assert "after-retry\n" in log_text


async def test_transient_tail_error_on_the_exited_tick_retries_not_abandons(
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
        console=[UnavailableError("tail backend down"), "the-full-line\n"],
    )
    install_fake_backend(fake)

    await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert fake.cancelled == []
    log_text = storage.read_console_tail(run.id, 1 << 20)
    assert log_text == "the-full-line\n"
