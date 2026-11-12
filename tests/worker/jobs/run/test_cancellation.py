"""Run job cancellation before and during the monitor, and the finalize order."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    UnavailableError,
)
from pypsa_app.backend.models import (
    Project,
    Run,
    RunStatus,
    utcnow,
)
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.services.runs.status import (
    REASON_TIMED_OUT,
)
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workdir.record import read_stamp
from pypsa_app.worker.jobs import run as run_job
from runner.models import JobStatusResponse
from tests.support.callbacks import record_callbacks
from tests.support.fakes.compute import (
    FakeComputeBackend,
    install_fake_backend,
)
from tests.support.timing import fast_timing

if TYPE_CHECKING:
    import pypsa
    from sqlalchemy.orm import Session

from tests.worker.jobs.run.helpers import (
    WORKFLOW_URL,
    _adopt,
    _backend,
    _CancelsThenReports,
    _execute,
    _make_clone_dir,
    _project,
    _queued_run,
    _row_at_collect,
    _running_run,
)

# --- pre-terminal and mid-flight cancellation --------------------------------


async def test_row_already_cancelled_before_launch_returns_without_callback(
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
    install_fake_backend(fake)
    sender = record_callbacks()

    await _execute(run)

    assert sender.sent == []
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

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        result = await super().status(job_id, workdir)
        if not self._cancelled_row:
            with new_session() as db:
                run = db.get(Run, self._run_id)
                run.status = RunStatus.CANCELLED
                run.status_reason = "cancelled by route"
                run.completed_at = utcnow()
                db.commit()
            self._cancelled_row = True
        return result


async def test_row_cancelled_by_route_mid_monitor_does_not_double_fire(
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
    install_fake_backend(fake)
    sender = record_callbacks()

    await _execute(run)

    assert sender.sent == []
    assert fake.cancelled == [str(run.id)]
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.status_reason == "cancelled by route"
    assert row.telemetry_missing is None
    assert "tail-after-cancel\n" in storage.read_console_tail(run.id, 1 << 20)


async def test_cancel_racing_a_monitor_failed_leaves_the_row_cancelled(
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
    install_fake_backend(fake)
    sender = record_callbacks()

    await _execute(run)  # would raise WorkflowFailedError had the flow ended FAILED

    assert sender.sent == []
    assert [c.payload["status"] for c in cancel_callbacks] == ["CANCELLED"]
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.status_reason is None
    assert row.exit_code is None


@pytest.mark.parametrize(("keep", "expected"), [(["/data/"], ["/data/"]), (None, [])])
async def test_run_keep_reaches_backend_create(
    db: Session,
    keep: list[str] | None,
    expected: list[str],
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(db, project, _backend(db), keep=keep)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(fake)

    await _execute(run)

    assert fake.created_keep == [expected]


async def test_run_cancelled_before_launch_pulls_nothing(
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
    install_fake_backend(fake)

    await _execute(run)

    assert fake.created == []
    assert fake.collected == []


async def test_duration_timeout_by_another_writer_stops_the_job_and_keeps_its_reason(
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

        async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
            if not self.done:
                self.done = True
                with new_session() as other:
                    row = other.get(Run, run.id)
                    row.status = RunStatus.FAILED
                    row.status_reason = REASON_TIMED_OUT
                    other.commit()
            return await super().status(job_id, workdir)

    fake = _TimesOut(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=143),
        ]
    )
    install_fake_backend(fake)
    sender = record_callbacks()

    # The row settled FAILED, so the job body raises with it.
    with pytest.raises(run_job.WorkflowFailedError):
        await _execute(run)

    assert fake.cancelled == [str(run.id)]
    assert sender.sent == []
    assert fake.collected
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_TIMED_OUT


async def test_monitor_gives_up_waiting_for_exit_after_the_settled_timeout(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    # Never reports `exited`, even after the stop.
    fake = _CancelsThenReports(
        [JobStatusResponse(job_id="x", state="running")], run.id, []
    )
    install_fake_backend(fake)

    await _execute(run, fast_timing(settled_exit_timeout=0.2, monitor_interval=0.05))

    assert fake.cancelled == [str(run.id)]
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED


async def test_monitor_returns_at_the_settled_deadline_despite_transient_errors(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    # After the settled-elsewhere stop, every poll errors transiently.
    fake = _CancelsThenReports(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="running"),
            *([UnavailableError("down")] * 200),
        ],
        run.id,
        [],
    )
    install_fake_backend(fake)

    # Returns at the deadline, not after the 120-error cap.
    await _execute(run, fast_timing(settled_exit_timeout=0.2, monitor_interval=0.05))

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

    async def create(self, job_id: str, spec: object) -> tuple[JobStatusResponse, bool]:
        result = await super().create(job_id, spec)  # type: ignore[arg-type]
        with new_session() as other:
            row = other.get(Run, self._run_id)
            row.status = RunStatus.CANCELLED
            row.completed_at = utcnow()
            other.commit()
        return result


async def test_row_settled_while_create_is_in_flight_cancels_the_created_job(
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
    install_fake_backend(fake)
    sender = record_callbacks()

    await _execute(run)

    assert len(fake.created) == 1
    # Repeat cancels are idempotent by design, so only the job matters.
    assert set(fake.cancelled) == {str(run.id)}
    assert sender.sent == []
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


async def test_fresh_terminal_fires_the_callback_exactly_once_after_the_pull(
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
    install_fake_backend(fake)
    order: list[str] = []
    seen: list[dict[str, object]] = []
    sender = record_callbacks()

    def _on_collect() -> None:
        order.append("collect")
        assert sender.sent == []  # the callback has not gone out yet
        _row_at_collect(run.id, seen)

    fake.on_collect = _on_collect

    await _execute(run)

    assert [(p.payload["run_id"], p.payload["status"]) for p in sender.sent] == [
        (str(run.id), RunStatus.COMPLETED.value)
    ]
    assert order == ["collect"]
    assert len(sender.sent) == 1
    assert seen[0]["status"] is RunStatus.RUNNING
    assert seen[0]["completed_at"] is None
    assert seen[0]["job_open"] is True
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.completed_at is not None


async def test_finalize_reconciles_the_outputs_while_running_and_before_the_terminal(
    db: Session, monkeypatch: pytest.MonkeyPatch, sample_network: pypsa.Network
) -> None:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(db, project, _backend(db))
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(fake)
    root = project_dir(project)
    record = root / "results" / "study.record"

    def _on_collect() -> None:
        (root / "results").mkdir(exist_ok=True)
        sample_network.export_to_netcdf(root / "results" / "study.nc")

    fake.on_collect = _on_collect
    real = run_job.reconcile
    seen: list[dict[str, object]] = []

    def _probe(proj: Project, **kwargs: object) -> None:
        with new_session() as peek:
            before = peek.get(Run, run.id).status
        real(proj, **kwargs)
        with new_session() as peek:
            after = peek.get(Run, run.id).status
        seen.append(
            {
                "before": before,
                "after": after,
                "run": kwargs["run"].id,
                "stamped": read_stamp(record),
            }
        )

    monkeypatch.setattr(run_job, "reconcile", _probe)

    await _execute(run)

    assert len(seen) == 1
    assert seen[0]["before"] is RunStatus.RUNNING
    assert seen[0]["after"] is RunStatus.RUNNING
    assert seen[0]["run"] == run.id
    stamp = seen[0]["stamped"]
    assert stamp is not None
    assert stamp.run_id == str(run.id)
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED


async def test_failed_run_is_still_running_during_the_pull_and_calls_back_after(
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
    install_fake_backend(fake)
    order: list[str] = []
    seen: list[dict[str, object]] = []
    sender = record_callbacks()

    def _on_collect() -> None:
        order.append("collect")
        assert sender.sent == []  # the callback has not gone out yet
        _row_at_collect(run.id, seen)

    fake.on_collect = _on_collect

    with pytest.raises(run_job.WorkflowFailedError):
        await _execute(run)

    assert order == ["collect"]
    assert len(sender.sent) == 1
    assert [p.payload["status"] for p in sender.sent] == [RunStatus.FAILED.value]
    assert seen[0]["status"] is RunStatus.RUNNING
    assert seen[0]["completed_at"] is None
    assert seen[0]["job_open"] is True
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.exit_code == 2


async def test_instant_exit_at_launch_completes_with_started_at_backfilled(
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
    install_fake_backend(fake)
    sender = record_callbacks()

    await _execute(run)

    assert [p.payload["status"] for p in sender.sent] == [RunStatus.COMPLETED.value]
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.started_at is not None
    assert row.completed_at is not None


async def test_launch_stamps_running_when_the_backend_creates_queued(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend([JobStatusResponse(job_id="x", state="queued")])
    spec = run_job.RunSpec(
        run_id=run.id,
        project_id=project.id,
        backend_id=backend_row.id,
        backend_name="b",
        workdir=Path("/tmp/does-not-matter"),
        in_place=False,
        workflow_url=WORKFLOW_URL,
        configfile=None,
        snakemake_args=None,
        pull=None,
        keep=[],
    )

    await run_job.launch(spec, fake, fast_timing())

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.RUNNING
    assert row.started_at is not None


async def test_adoption_of_an_exited_job_pulls_while_running_then_settles_once(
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
    order: list[str] = []
    seen: list[dict[str, object]] = []

    def _on_collect() -> None:
        order.append("collect")
        assert sender.sent == []  # the callback has not gone out yet
        _row_at_collect(run.id, seen)

    fake.on_collect = _on_collect
    sender = record_callbacks()
    await _adopt(run)

    assert order == ["collect"]
    assert len(sender.sent) == 1
    assert seen[0]["status"] is RunStatus.RUNNING
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED


async def test_row_cancelled_by_route_mid_monitor_still_pulls_and_keeps_cancelled(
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
    install_fake_backend(fake)
    sender = record_callbacks()

    await _execute(run)

    assert len(fake.collected) == 1
    assert sender.sent == []
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED
