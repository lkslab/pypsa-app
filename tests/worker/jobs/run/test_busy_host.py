"""Run job launch against a busy exec host."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    UnavailableError,
)
from pypsa_app.backend.models import (
    Run,
    RunJobCauseClass,
    RunStatus,
)
from pypsa_app.backend.services.runs.compute import BackendBusyError
from pypsa_app.backend.services.runs.record import job_rows
from pypsa_app.worker.jobs import run as run_job
from pypsa_app.worker.jobs.run import execute_run
from runner.models import JobStatusResponse
from tests.support import evidence
from tests.support.events import (
    job_info,
    jsonl,
)
from tests.support.fakes.compute import (
    FakeComputeBackend,
    install_fake_backend,
)
from tests.support.timing import FakeClock, fast_timing

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

from tests.worker.jobs.run.helpers import (
    _backend,
    _execute,
    _make_clone_dir,
    _project,
    _queued_run,
)

# --- a busy exec host: launch polls create -----------------------------------


async def test_launch_polls_through_busy_503s_then_launches(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    busy = BackendBusyError("the exec host has no free slot")
    fake = FakeComputeBackend(
        [busy, busy, JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(fake)
    clock = FakeClock()

    await execute_run(
        run.id,
        adoption=False,
        timing=fast_timing(clock, busy_poll_seconds=10.0, monitor_interval=0.0),
    )

    assert len(fake.created) == 3
    assert clock.now == 20.0
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED


async def test_launch_busy_poll_aborts_when_the_row_settles(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)

    class _SettlingBusyBackend(FakeComputeBackend):
        async def create(self, job_id, spec):  # type: ignore[no-untyped-def]
            with new_session() as session:
                row = session.get(Run, run.id)
                row.status = RunStatus.CANCELLED
                session.commit()
            return await super().create(job_id, spec)

    fake = _SettlingBusyBackend([BackendBusyError("the exec host has no free slot")])
    install_fake_backend(fake)

    await _execute(run)

    assert len(fake.created) == 1
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED


async def test_launch_does_not_poll_on_a_plain_transient_error(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only `BackendBusyError` polls, an `UnavailableError` takes the launch retry."""
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [
            UnavailableError("gateway"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ]
    )
    install_fake_backend(fake)
    slept: list[float] = []
    clock = FakeClock()

    async def _record(seconds: float) -> None:
        slept.append(seconds)
        await clock.sleep(seconds)

    await _execute(run, fast_timing(clock, sleep=_record, busy_poll_seconds=1234.0))

    assert 1234.0 not in slept


async def test_evidence_events_skip_the_hub_log_read_and_carry_the_cause(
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
    install_fake_backend(fake)
    reads: list[str] = []
    original = fake.read_workdir_tail

    def spy(workdir, path, limit):
        reads.append(path)
        return original(workdir, path, limit)

    monkeypatch.setattr(fake, "read_workdir_tail", spy)

    with pytest.raises(run_job.WorkflowFailedError):
        await _execute(run)

    db.expire_all()
    (job,) = job_rows(db, run.id)
    assert reads == []
    assert job.cause == evidence.ZENODO_CAUSE
    assert job.cause_class == RunJobCauseClass.EXTERNAL_TRANSIENT
