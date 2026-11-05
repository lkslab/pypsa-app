"""Run job adoption: resuming a run whose original worker died."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    NotFoundError,
)
from pypsa_app.backend.models import (
    BackendType,
    Run,
    RunJobStatus,
    RunStatus,
)
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.services.runs.record import job_rows
from pypsa_app.backend.services.runs.status import (
    REASON_JOB_UNKNOWN,
    REASON_NONZERO_EXIT,
)
from pypsa_app.worker.jobs import run as run_job
from runner.models import JobStatusResponse
from tests.support.callbacks import record_callbacks
from tests.support.events import (
    TS,
    job_finished,
    job_info,
    job_started,
    jsonl,
    progress,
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
    _CancelsThenReports,
    _make_clone_dir,
    _project,
    _running_run,
)

# --- adoption: resuming a run whose original worker died ------------------------


async def test_adoption_of_live_job_resumes_console_from_log_size_and_events_from_zero(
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
    install_fake_backend(fake)

    await _adopt(run)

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


async def test_adoption_replaying_already_applied_events_leaves_no_duplicate_job_rows(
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
    install_fake_backend(fake)

    await _adopt(run)

    db.expire_all()
    jobs = job_rows(db, run.id)
    assert len(jobs) == 1
    assert jobs[0].status is RunJobStatus.COMPLETED
    assert db.get(Run, run.id).status is RunStatus.COMPLETED
    assert db.get(Run, run.id).telemetry_missing is False


async def test_adoption_of_already_exited_job_finalizes_normally(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _running_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=1)]
    )
    install_fake_backend(fake)

    with pytest.raises(run_job.WorkflowFailedError):
        await _adopt(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.exit_code == 1
    assert row.status_reason == REASON_NONZERO_EXIT.format(code=1)
    assert row.completed_at is not None


async def test_adoption_of_unknown_job_marks_row_crashed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _running_run(db, project, backend_row)
    fake = FakeComputeBackend([NotFoundError("gone")])
    install_fake_backend(fake)

    with pytest.raises(run_job.WorkflowFailedError):
        await _adopt(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CRASHED
    assert row.status_reason == REASON_JOB_UNKNOWN


async def test_adoption_fires_the_callback_exactly_once(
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
    install_fake_backend(fake)
    sender = record_callbacks()

    await _adopt(run)

    assert [(p.payload["run_id"], p.payload["status"]) for p in sender.sent] == [
        (str(run.id), RunStatus.COMPLETED.value)
    ]


async def test_adoption_of_a_cancelled_local_run_in_server_mode_stops_the_job_once(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In server mode the API skips the local sentinel's stop, so the run's monitor is
    the only thing that ends the job.
    """
    settings_override(mode="server")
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
    install_fake_backend(fake)

    await _adopt(run)

    assert fake.cancelled == [str(run.id)]
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED
