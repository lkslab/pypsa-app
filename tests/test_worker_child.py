"""The job child's decisions, in-process over the per-test database.

``child.main`` is called the way ``python -m pypsa_app.worker.child`` calls it;
``FakeComputeBackend`` stands in for the compute backend.
"""

from __future__ import annotations

import asyncio
import os
import signal
import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend import jobs
from pypsa_app.backend.jobs import RUN_ATTEMPTS_CAP, TASK_ATTEMPTS_CAP
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Project,
    Run,
    RunStatus,
    StudyRun,
    Task,
    TaskStatus,
)
from pypsa_app.backend.services.runs.status import REASON_WORKER_LOST
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.worker import child
from pypsa_app.worker.jobs import run as run_job
from pypsa_app.worker.jobs import settle as settle_job
from pypsa_app.worker.jobs import task as task_job
from runner.models import JobStatusResponse
from tests.helpers.compute import FakeComputeBackend, install_fake_backend
from tests.helpers.git import mark_checkout
from tests.helpers.study import study_of

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

WORKFLOW_URL = "https://example.invalid/workflow.git"


@pytest.fixture
def app(app_factory):
    return app_factory()


@pytest.fixture(autouse=True)
def _fast_monitor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_job, "MONITOR_INTERVAL", 0.0)
    monkeypatch.setattr(run_job, "LAUNCH_RETRY_SECONDS", 0.0)


def _run(db: Session, status: RunStatus, **fields: object) -> Run:
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}")
    backend = ComputeBackendRow(
        name=f"b-{uuid.uuid4().hex[:6]}", type=BackendType.SLURM_SSH, is_active=True
    )
    db.add_all([project, backend])
    db.flush()
    mark_checkout(project_dir(project))
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        backend_id=backend.id,
        workflow=WORKFLOW_URL,
        status=status,
        **fields,
    )
    db.add(run)
    jobs.enqueue(db, "run", run.id, group_key=f"project:{project.id}")
    db.commit()
    return run


def _set_attempts(db: Session, kind: str, ref_id: uuid.UUID, attempts: int) -> None:
    job = jobs.open_job(db, kind, ref_id)  # type: ignore[arg-type]
    assert job is not None
    job.attempts = attempts
    db.commit()


def _fake_exited(**kwargs: object) -> FakeComputeBackend:
    return FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0, **kwargs)]
    )


def _settled(db: Session, run: Run) -> Run:
    db.expire_all()
    row = db.get(Run, run.id)
    assert row is not None
    return row


def test_adopts_a_running_row(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    run = _run(db, RunStatus.RUNNING)
    fake = install_fake_backend(monkeypatch, _fake_exited())

    assert child.main(["run", str(run.id)]) == 0

    assert fake.created == []
    assert _settled(db, run).status is RunStatus.COMPLETED
    assert jobs.open_job(db, "run", run.id) is None


def test_starts_a_queued_row(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    run = _run(db, RunStatus.QUEUED)
    fake = install_fake_backend(
        monkeypatch,
        FakeComputeBackend(
            [
                JobStatusResponse(job_id="x", state="running"),
                JobStatusResponse(job_id="x", state="exited", exit_code=0),
            ]
        ),
    )

    assert child.main(["run", str(run.id)]) == 0

    assert len(fake.created) == 1
    assert _settled(db, run).status is RunStatus.COMPLETED


def test_a_failed_run_still_exits_zero(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db, RunStatus.RUNNING)
    install_fake_backend(
        monkeypatch,
        FakeComputeBackend(
            [JobStatusResponse(job_id="x", state="exited", exit_code=1)]
        ),
    )

    assert child.main(["run", str(run.id)]) == 0

    assert _settled(db, run).status is RunStatus.FAILED


def test_a_run_past_the_attempts_cap_is_settled_crashed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db, RunStatus.RUNNING)
    _set_attempts(db, "run", run.id, RUN_ATTEMPTS_CAP + 1)
    fake = install_fake_backend(monkeypatch, _fake_exited())

    assert child.main(["run", str(run.id)]) == 0

    row = _settled(db, run)
    assert row.status is RunStatus.CRASHED
    assert row.status_reason == REASON_WORKER_LOST
    assert fake.created == []
    assert jobs.open_job(db, "run", run.id) is None


def test_a_run_at_the_attempts_cap_still_runs(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db, RunStatus.RUNNING)
    _set_attempts(db, "run", run.id, RUN_ATTEMPTS_CAP)
    install_fake_backend(monkeypatch, _fake_exited())

    assert child.main(["run", str(run.id)]) == 0

    assert _settled(db, run).status is RunStatus.COMPLETED


def test_a_settled_or_missing_run_only_closes_its_job(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = _run(db, RunStatus.COMPLETED)
    gone = uuid.uuid4()
    jobs.enqueue(db, "run", gone, group_key=None)
    db.commit()
    fake = install_fake_backend(monkeypatch, _fake_exited())

    assert child.main(["run", str(done.id)]) == 0
    assert child.main(["run", str(gone)]) == 0

    db.expire_all()
    assert jobs.open_job(db, "run", done.id) is None
    assert jobs.open_job(db, "run", gone) is None
    assert fake.created == []
    assert _settled(db, done).status is RunStatus.COMPLETED


class _StoppingFake(FakeComputeBackend):
    def __init__(self, stop: object) -> None:
        super().__init__([JobStatusResponse(job_id="x", state="running")])
        self._stop = stop

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        if callable(self._stop):
            self._stop()
            # The SIGTERM handler cancels this task out of the sleep.
            await asyncio.sleep(10)
            pytest.fail("SIGTERM did not cancel the run task")
        raise run_job.WorkerStopping


def test_worker_stopping_exits_one_and_leaves_the_row_running(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db, RunStatus.RUNNING)
    install_fake_backend(monkeypatch, _StoppingFake(stop=None))

    assert child.main(["run", str(run.id)]) == 1

    row = _settled(db, run)
    assert row.status is RunStatus.RUNNING
    assert row.completed_at is None
    assert jobs.open_job(db, "run", run.id) is not None


def test_sigterm_outside_the_committed_region_stops_the_run(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db, RunStatus.RUNNING)
    install_fake_backend(
        monkeypatch,
        _StoppingFake(stop=lambda: os.kill(os.getpid(), signal.SIGTERM)),
    )
    before = signal.getsignal(signal.SIGTERM)

    assert child.main(["run", str(run.id)]) == 1

    assert signal.getsignal(signal.SIGTERM) is before
    assert _settled(db, run).status is RunStatus.RUNNING
    assert jobs.open_job(db, "run", run.id) is not None


def test_sigterm_inside_the_committed_region_finishes_the_callback(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db, RunStatus.RUNNING, callback_url="http://listener.invalid/hook")
    install_fake_backend(monkeypatch, _fake_exited())
    sent: list[object] = []

    def send(pending: object) -> None:
        os.kill(os.getpid(), signal.SIGTERM)
        sent.append(pending)

    monkeypatch.setattr(run_job, "send_pending", send)

    assert child.main(["run", str(run.id)]) == 0

    assert len(sent) == 1
    assert sent[0] is not None
    assert _settled(db, run).status is RunStatus.COMPLETED


def test_sigterm_after_the_terminal_write_does_not_cancel_the_backend_stop(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db, RunStatus.RUNNING, callback_url="http://listener.invalid/hook")

    class _YieldingStop(FakeComputeBackend):
        async def stop(self) -> None:
            await asyncio.sleep(0.05)

    install_fake_backend(
        monkeypatch,
        _YieldingStop([JobStatusResponse(job_id="x", state="exited", exit_code=0)]),
    )
    sent: list[object] = []

    def send(pending: object) -> None:
        os.kill(os.getpid(), signal.SIGTERM)
        sent.append(pending)

    monkeypatch.setattr(run_job, "send_pending", send)

    assert child.main(["run", str(run.id)]) == 0

    assert len(sent) == 1
    assert _settled(db, run).status is RunStatus.COMPLETED


def test_sigterm_during_the_backend_stop_on_a_skip_path_exits_one(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db, RunStatus.RUNNING)

    class _SigtermInStop(_StoppingFake):
        async def stop(self) -> None:
            os.kill(os.getpid(), signal.SIGTERM)
            await asyncio.sleep(10)
            pytest.fail("SIGTERM did not cancel the backend stop")

    install_fake_backend(monkeypatch, _SigtermInStop(stop=None))

    assert child.main(["run", str(run.id)]) == 1

    assert _settled(db, run).status is RunStatus.RUNNING
    assert jobs.open_job(db, "run", run.id) is not None


async def test_request_stop_ignores_a_settled_run() -> None:
    async def pending() -> None:
        await asyncio.sleep(10)

    task = asyncio.ensure_future(pending())
    await asyncio.sleep(0)
    run_job._gate.settled = True
    run_job.request_stop(task)
    await asyncio.sleep(0)

    assert not task.cancelled()
    assert not run_job._gate.stopping
    task.cancel()


def test_stop_gate_raises_outside_and_is_deferred_inside() -> None:
    with pytest.raises(run_job.WorkerStopping):
        run_job.deliver_stop()
    with run_job.stop_deferred():
        run_job.deliver_stop()
    with pytest.raises(run_job.WorkerStopping):
        run_job.deliver_stop()


@pytest.fixture(autouse=True)
def _reset_stop_gate() -> None:
    run_job._gate.settled = False
    run_job._gate.stopping = False


async def test_request_stop_cancels_a_pending_task_unless_deferred() -> None:
    async def pending() -> None:
        await asyncio.sleep(10)

    task = asyncio.ensure_future(pending())
    await asyncio.sleep(0)
    with run_job.stop_deferred():
        run_job.request_stop(task)
    await asyncio.sleep(0)
    assert not task.cancelled()
    assert not run_job._gate.stopping

    run_job.request_stop(task)
    run_job._gate.stopping = False
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_request_stop_ignores_a_finished_task() -> None:
    async def done() -> None:
        return None

    task = asyncio.ensure_future(done())
    await task
    run_job.request_stop(task)

    assert not run_job._gate.stopping


def _task(db: Session, status: TaskStatus) -> Task:
    task = Task(
        id=uuid.uuid4(), kind="upload", status=status, label="t", payload={"k": 1}
    )
    db.add(task)
    jobs.enqueue(db, "task", task.id, group_key=None)
    db.commit()
    return task


def test_a_task_past_the_attempts_cap_is_settled_failed(db: Session) -> None:
    task = _task(db, TaskStatus.QUEUED)
    _set_attempts(db, "task", task.id, TASK_ATTEMPTS_CAP + 1)

    assert child.main(["task", str(task.id)]) == 0

    db.expire_all()
    row = db.get(Task, task.id)
    assert row is not None
    assert row.status is TaskStatus.FAILED
    assert row.error == f"gave up after {TASK_ATTEMPTS_CAP + 1} attempts"
    assert row.finished_at is not None
    assert jobs.open_job(db, "task", task.id) is None


def test_a_settled_task_only_closes_its_job(db: Session) -> None:
    task = _task(db, TaskStatus.SUCCEEDED)

    assert child.main(["task", str(task.id)]) == 0

    db.expire_all()
    assert jobs.open_job(db, "task", task.id) is None


def test_a_task_runs_its_body(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    task = _task(db, TaskStatus.QUEUED)
    seen: list[dict[str, object]] = []

    def body(payload: dict[str, object]) -> dict[str, object]:
        seen.append(payload)
        return {"ok": True}

    monkeypatch.setitem(task_job.TASK_BODIES, "upload", body)

    assert child.main(["task", str(task.id)]) == 0

    db.expire_all()
    row = db.get(Task, task.id)
    assert row is not None
    assert row.status is TaskStatus.SUCCEEDED
    assert seen == [{"k": 1}]
    assert jobs.open_job(db, "task", task.id) is None


def test_a_crashing_body_other_than_the_task_exits_one(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _task(db, TaskStatus.QUEUED)

    def boom(*_args: object) -> object:
        raise RuntimeError

    monkeypatch.setattr(task_job, "execute_task", boom)

    assert child.main(["task", str(task.id)]) == 1


def _bundle_run(db: Session, status: RunStatus = RunStatus.FAILED) -> Run:
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}")
    db.add(project)
    db.flush()
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="w",
        status=status,
        study_id=study_of(db, project).id,
        configfile="x",
    )
    db.add(run)
    jobs.enqueue(db, "settle", run.id, group_key=f"run:{run.id}")
    db.commit()
    return run


def test_a_settle_job_of_a_missing_run_only_closes_its_job(db: Session) -> None:
    run_id = uuid.uuid4()
    jobs.enqueue(db, "settle", run_id, group_key=f"run:{run_id}")
    db.commit()

    assert child.main(["settle", str(run_id)]) == 0

    db.expire_all()
    assert jobs.open_job(db, "settle", run_id) is None
    assert db.get(StudyRun, run_id) is None


def test_a_settle_job_writes_the_verdict_row(db: Session) -> None:
    run = _bundle_run(db)

    assert child.main(["settle", str(run.id)]) == 0

    db.expire_all()
    row = db.get(StudyRun, run.id)
    assert row is not None
    assert row.verdict == "infra-error"
    assert row.findings[0]["code"] == "study-run-unlinked"
    assert jobs.open_job(db, "settle", run.id) is None


def test_a_settle_job_past_the_attempts_cap_writes_the_give_up_row(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _bundle_run(db)
    _set_attempts(db, "settle", run.id, TASK_ATTEMPTS_CAP + 1)
    monkeypatch.setattr(settle_job, "settle_study_run", pytest.fail)

    assert child.main(["settle", str(run.id)]) == 0

    db.expire_all()
    row = db.get(StudyRun, run.id)
    assert row is not None
    assert row.verdict == "infra-error"
    assert row.cause is None
    assert row.findings == [
        {
            "level": "fail",
            "code": "settlement-gave-up",
            "msg": f"settlement gave up after {TASK_ATTEMPTS_CAP + 1} attempts",
        }
    ]
    assert jobs.open_job(db, "settle", run.id) is None


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["run"],
        ["bogus", str(uuid.uuid4())],
        ["turn", str(uuid.uuid4())],
        ["run", "not-a-uuid"],
    ],
    ids=["empty", "no-ref", "unknown-kind", "in-loop-kind", "bad-uuid"],
)
def test_bad_arguments_exit_two(argv: list[str]) -> None:
    assert child.main(argv) == 2
