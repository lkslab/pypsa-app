"""The run job's job row: terminal write, cancel flag and worker stop."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    UnavailableError,
)
from pypsa_app.backend.models import (
    Job,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.runs.compute import BackendBusyError
from pypsa_app.backend.services.runs.status import (
    REASON_SUBMIT_FAILED,
    REASON_WORKDIR_UNAVAILABLE,
    transition,
)
from pypsa_app.worker.jobs import run as run_job
from runner.models import JobStatusResponse
from tests.support.callbacks import record_callbacks
from tests.support.fakes.compute import (
    FakeComputeBackend,
    install_fake_backend,
)
from tests.support.jobs import drain_jobs
from tests.support.timing import fast_timing

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

from tests.worker.jobs.run.helpers import (
    _backend,
    _execute,
    _make_clone_dir,
    _project,
    _queued_run,
)

# --- the job row: terminal write, cancel flag, worker stop -------------------


def _flag_cancel(run_id: uuid.UUID) -> None:
    with new_session() as other:
        jobs.request_cancel(other, "run", run_id)
        other.commit()


async def test_terminal_write_marks_the_job_done(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(db, project, _backend(db))
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(fake)

    await _execute(run)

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


class _StoppingFake(FakeComputeBackend):
    """Raises `WorkerStopping` on the Nth `status` call, as the child's SIGTERM does."""

    def __init__(self, stop_after: int) -> None:
        super().__init__([JobStatusResponse(job_id="x", state="running")])
        self._stop_after = stop_after
        self._calls = 0

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        self._calls += 1
        if self._calls >= self._stop_after:
            raise run_job.WorkerStopping
        return await super().status(job_id, workdir)


class _CancelFlagAfterFirstTick(FakeComputeBackend):
    """Sets the job's cancel flag the way the cancel service does, mid-monitor."""

    def __init__(
        self, statuses: list[JobStatusResponse | Exception], run_id: uuid.UUID
    ):
        super().__init__(statuses)
        self._run_id = run_id
        self._flagged = False

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        result = await super().status(job_id, workdir)
        if not self._flagged:
            self._flagged = True
            _flag_cancel(self._run_id)
        return result


async def test_cancel_flag_mid_monitor_stops_the_job_pulls_and_settles_cancelled_once(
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
    install_fake_backend(fake)
    sender = record_callbacks()

    settled = await _execute(run)

    assert settled is RunStatus.CANCELLED
    assert [p.payload["status"] for p in sender.sent] == ["CANCELLED"]
    assert fake.cancelled == [str(run.id)]
    assert len(fake.collected) == 1
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.exit_code is None
    assert row.telemetry_missing is None
    assert jobs.open_job(db, "run", run.id) is None


async def test_cancel_flag_during_the_busy_poll_settles_cancelled_without_stop_or_pull(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(db, project, _backend(db))

    class _FlagsOnBusy(FakeComputeBackend):
        async def create(self, job_id, spec):  # type: ignore[no-untyped-def]
            _flag_cancel(run.id)
            return await super().create(job_id, spec)

    fake = _FlagsOnBusy([BackendBusyError("the exec host has no free slot")])
    install_fake_backend(fake)

    settled = await _execute(run)

    assert settled is RunStatus.CANCELLED
    assert len(fake.created) == 1
    assert fake.cancelled == []
    assert fake.collected == []
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED
    assert jobs.open_job(db, "run", run.id) is None


async def test_cancel_flag_between_claim_and_launch_settles_cancelled_creating_nothing(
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
    install_fake_backend(fake)
    sender = record_callbacks()
    _flag_cancel(run.id)

    settled = await _execute(run)

    assert settled is RunStatus.CANCELLED
    assert [p.payload["status"] for p in sender.sent] == ["CANCELLED"]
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
    sent: list[object],
    status: RunStatus,
) -> None:
    assert fake.cancelled == []
    assert fake.collected == []
    assert sent == []
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is status
    assert row.completed_at is None
    job = jobs.open_job(db, "run", run.id)
    assert job is not None
    assert job.cancel_requested is False


async def test_worker_stopping_during_create_leaves_the_row_and_job_untouched(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(
        db, project, _backend(db), callback_url="http://listener.invalid/hook"
    )

    class _StopsOnCreate(FakeComputeBackend):
        async def create(self, job_id, spec):  # type: ignore[no-untyped-def]
            raise run_job.WorkerStopping

    fake = _StopsOnCreate()
    install_fake_backend(fake)
    sender = record_callbacks()

    with pytest.raises(run_job.WorkerStopping):
        await _execute(run)

    _assert_untouched_after_worker_stopping(
        db, run, fake, sender.sent, RunStatus.QUEUED
    )


async def test_worker_stopping_during_the_busy_poll_leaves_the_row_and_job_untouched(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(
        db, project, _backend(db), callback_url="http://listener.invalid/hook"
    )
    fake = FakeComputeBackend([BackendBusyError("the exec host has no free slot")])
    install_fake_backend(fake)
    sender = record_callbacks()

    async def _stop(_seconds: float) -> None:
        raise run_job.WorkerStopping

    with pytest.raises(run_job.WorkerStopping):
        await _execute(run, fast_timing(sleep=_stop))

    _assert_untouched_after_worker_stopping(
        db, run, fake, sender.sent, RunStatus.QUEUED
    )


async def test_worker_stopping_during_collect_leaves_the_run_running_and_the_job_live(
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
    install_fake_backend(fake)
    sender = record_callbacks()

    with pytest.raises(run_job.WorkerStopping):
        await _execute(run)

    assert len(fake.collected) == 1
    assert fake.cancelled == []
    assert sender.sent == []
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.RUNNING
    assert row.completed_at is None
    assert jobs.open_job(db, "run", run.id) is not None


async def test_keyboard_interrupt_mid_monitor_settles_cancelled_cancelling_before_pull(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(db, project, _backend(db))
    order: list[str] = []

    class _Interrupted(_StoppingFake):
        async def status(self, job_id, workdir):  # type: ignore[no-untyped-def]
            try:
                return await super().status(job_id, workdir)
            except run_job.WorkerStopping:
                raise KeyboardInterrupt from None

        async def cancel(self, job_id, workdir):  # type: ignore[no-untyped-def]
            order.append("cancel")
            return await super().cancel(job_id, workdir)

        async def collect(self, job_id, workdir, pull):  # type: ignore[no-untyped-def]
            order.append("collect")
            return await super().collect(job_id, workdir, pull)

    install_fake_backend(_Interrupted(stop_after=3))

    with pytest.raises(KeyboardInterrupt):
        await _execute(run)

    assert order == ["cancel", "collect"]
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED
    assert jobs.open_job(db, "run", run.id) is None


async def test_worker_stopping_mid_monitor_writes_nothing_and_leaves_the_job_live(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(
        db, project, _backend(db), callback_url="http://listener.invalid/hook"
    )
    fake = _StoppingFake(stop_after=3)
    install_fake_backend(fake)
    sender = record_callbacks()

    with pytest.raises(run_job.WorkerStopping):
        await _execute(run)

    assert fake.cancelled == []
    assert fake.collected == []
    assert sender.sent == []
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.RUNNING
    assert row.completed_at is None
    job = jobs.open_job(db, "run", run.id)
    assert job is not None
    assert job.cancel_requested is False


async def _cancel_with_stop_set() -> None:
    run_job._gate.stopping = True
    task = asyncio.current_task()
    assert task is not None
    task.cancel()
    await asyncio.Event().wait()


async def test_a_stop_cancel_mid_monitor_becomes_worker_stopping_with_no_epilogue(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(
        db, project, _backend(db), callback_url="http://listener.invalid/hook"
    )

    class _Cancelled(FakeComputeBackend):
        async def status(self, job_id, workdir):  # type: ignore[no-untyped-def]
            await _cancel_with_stop_set()

    fake = _Cancelled([JobStatusResponse(job_id="x", state="running")])
    install_fake_backend(fake)
    sender = record_callbacks()

    with pytest.raises(run_job.WorkerStopping) as info:
        await _execute(run)

    assert isinstance(info.value.__cause__, asyncio.CancelledError)
    assert not run_job._gate.stopping
    _assert_untouched_after_worker_stopping(
        db, run, fake, sender.sent, RunStatus.RUNNING
    )


async def test_a_stop_cancel_during_the_epilogue_collect_becomes_worker_stopping(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(
        db, project, _backend(db), callback_url="http://listener.invalid/hook"
    )

    class _CancelledInCollect(FakeComputeBackend):
        async def collect(self, job_id, workdir, pull):  # type: ignore[no-untyped-def]
            self.collected.append((job_id, workdir, pull))
            await _cancel_with_stop_set()

    fake = _CancelledInCollect(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(fake)
    sender = record_callbacks()

    with pytest.raises(run_job.WorkerStopping):
        await _execute(run)

    assert not run_job._gate.stopping
    assert fake.cancelled == []
    assert sender.sent == []
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.RUNNING
    assert jobs.open_job(db, "run", run.id) is not None


async def test_cancelled_error_without_a_stop_request_settles_cancelled(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(db, project, _backend(db))

    class _Cancelled(FakeComputeBackend):
        async def status(self, job_id, workdir):  # type: ignore[no-untyped-def]
            raise asyncio.CancelledError

    install_fake_backend(_Cancelled([JobStatusResponse(job_id="x", state="running")]))

    with pytest.raises(asyncio.CancelledError):
        await _execute(run)

    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED
    assert jobs.open_job(db, "run", run.id) is None


async def test_a_fourth_transient_launch_failure_settles_failed_submit_failed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(db, project, _backend(db))
    fake = FakeComputeBackend([UnavailableError("backend restarting")])
    install_fake_backend(fake)

    with pytest.raises(UnavailableError):
        await _execute(run)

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
        FakeComputeBackend(
            [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
        ),
    )

    assert drain_jobs(kinds=("run",)) == 1

    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED


def test_a_workdir_that_cannot_be_restored_fails_the_run_at_entry(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    run = _queued_run(db, project, _backend(db))
    monkeypatch.setattr(run_job, "ensure_current", lambda *_a, **_k: 1 / 0)

    assert run_job.entry(run.id) == 0

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_WORKDIR_UNAVAILABLE
    assert jobs.open_job(db, "run", run.id) is None
