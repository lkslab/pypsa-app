"""`run_cell_run` as the worker's `cell_run` runner: a report's cells through the
process runtime into the run row, and every way the job can be told to stop."""

from __future__ import annotations

import hashlib
import sys
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend import jobs
from pypsa_app.backend.agent import cell_job
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Job,
    Project,
    Report,
    ReportCellRun,
    ReportRunStatus,
)
from pypsa_app.backend.services.agent.turn_log import MemoryTurnLog
from pypsa_app.backend.services.reports import cell_runs
from pypsa_app.backend.workdir.paths import project_dir, write_report_outputs
from pypsa_app.worker import loop
from runner.calls.runtime import ProcessRuntime
from runner.errors import ExecutorError
from tests.helpers.users import add_project, add_user
from tests.helpers.waiting import async_wait_for
from tests.helpers.worker import serving_worker

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

WAIT = 30.0


def _exec() -> dict[str, Any]:
    return {
        "python": sys.executable,
        "timeout": 30,
        "output_cap": 100_000,
        "default_repo_url": "http://repo",
        "dryrun_timeout": 30,
        "report_run_timeout": 30,
    }


class _Run:
    """A running report cell run over ``codes``, its job open and sidecar seeded."""

    def __init__(self, db: Session, codes: list[str]) -> None:
        user = add_user(db)
        self.project: Project = add_project(db, user)
        project_dir(self.project).mkdir(parents=True, exist_ok=True)
        report = Report(project_id=self.project.id, name="r")
        db.add(report)
        db.commit()
        self.report_id = report.id
        cells = [
            {
                "index": i,
                "hash": hashlib.sha256(code.rstrip("\n").encode()).hexdigest(),
                "code": code,
            }
            for i, code in enumerate(codes)
        ]
        row = ReportCellRun(
            report_id=self.report_id,
            status=ReportRunStatus.RUNNING,
            total=len(codes),
            cells=cells,
        )
        db.add(row)
        db.flush()
        jobs.enqueue(db, "cell_run", row.id, group_key=f"report:{self.report_id}")
        db.commit()
        self.id: uuid.UUID = row.id
        write_report_outputs(
            self.project,
            self.report_id,
            {"cells": [{"hash": "old", "outputs": []} for _ in codes]},
        )

    def row(self) -> ReportCellRun:
        with new_session() as db:
            row = db.get(ReportCellRun, self.id)
            assert row is not None
            db.expunge(row)
            return row

    def job_done(self) -> bool:
        with new_session() as db:
            job = db.query(Job).filter_by(kind="cell_run", ref_id=self.id).one()
            return job.done_at is not None

    def request_cancel(self) -> None:
        with new_session() as db:
            jobs.request_cancel(db, "cell_run", self.id)
            db.commit()

    async def settled(self) -> ReportCellRun:
        return await async_wait_for(
            lambda: (
                row if (row := self.row()).status != ReportRunStatus.RUNNING else None
            ),
            timeout=WAIT,
            interval=0.05,
            message="the run never settled",
        )


@pytest.fixture(autouse=True)
def _env(app_factory, monkeypatch: pytest.MonkeyPatch) -> None:
    app_factory()
    monkeypatch.setattr(cell_runs, "exec_payload", _exec)


def _make(db: Session, *codes: str) -> _Run:
    return _Run(db, list(codes))


def _worker(*, with_exec: bool = True) -> Any:
    return serving_worker(
        kinds=frozenset({"cell_run"}),
        log=MemoryTurnLog(),
        exec=ProcessRuntime().surface() if with_exec else None,
    )


async def test_a_run_completes_the_reports_cells_through_the_process_runtime(
    engine_db: Session,
) -> None:
    run = _make(engine_db, "print('hi')", "1 + 1")

    async with _worker():
        row = await run.settled()

    assert row.status == ReportRunStatus.DONE
    assert row.cell_index == 2
    assert run.job_done()
    outputs = [c["hash"] for c in _sidecar(run)]
    assert outputs == [
        hashlib.sha256(c.encode()).hexdigest() for c in ("print('hi')", "1 + 1")
    ]


def _sidecar(run: _Run) -> list[dict[str, Any]]:
    from pypsa_app.backend.workdir.paths import read_report_outputs

    sidecar = read_report_outputs(run.project, run.report_id)
    assert sidecar is not None
    return sidecar["cells"]


async def test_a_failing_cell_settles_the_run_error(engine_db: Session) -> None:
    run = _make(engine_db, "1/0")

    async with _worker():
        row = await run.settled()

    assert row.status == ReportRunStatus.ERROR
    assert run.job_done()


async def test_cancel_settles_a_running_run_stopped(engine_db: Session) -> None:
    run = _make(engine_db, "import time\ntime.sleep(60)")

    async with _worker():
        await async_wait_for(
            lambda: True if run.row().current == 0 else None,
            timeout=WAIT,
            interval=0.05,
            message="the cell never started",
        )
        run.request_cancel()
        row = await run.settled()

    assert row.status == ReportRunStatus.STOPPED
    assert run.job_done()


async def test_a_stopping_worker_lets_a_short_run_finish_within_the_grace(
    engine_db: Session,
) -> None:
    run = _make(engine_db, "import time\ntime.sleep(1)")

    async with _worker() as worker:
        await async_wait_for(
            lambda: True if run.row().current == 0 else None,
            timeout=WAIT,
            interval=0.05,
            message="the cell never started",
        )
        worker.request_stop()
        row = await run.settled()

    assert row.status == ReportRunStatus.DONE
    assert run.job_done()


async def test_a_stopping_worker_settles_a_long_run_error_after_the_grace(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(loop, "TURN_STOP_GRACE", 0.3)
    run = _make(engine_db, "import time\ntime.sleep(60)")

    async with _worker() as worker:
        await async_wait_for(
            lambda: True if run.row().current == 0 else None,
            timeout=WAIT,
            interval=0.05,
            message="the cell never started",
        )
        worker.request_stop()
        row = await run.settled()

    assert row.status == ReportRunStatus.ERROR
    assert run.job_done()


async def test_a_run_past_its_timeout_ends_with_the_timeout_outcome(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cell_job, "settings", SimpleNamespace(report_run_job_timeout=1))
    run = _make(engine_db, "import time\ntime.sleep(60)")

    async with _worker():
        row = await run.settled()

    assert row.status == ReportRunStatus.TIMEOUT
    assert row.reason == "The run exceeded its time limit"
    assert run.job_done()


async def test_an_executor_failure_ends_with_the_error_outcome_and_its_detail(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise ExecutorError("the sandbox is unreachable")

    monkeypatch.setattr(cell_job, "run_cells", _boom)
    run = _make(engine_db, "print('never')")

    async with _worker():
        row = await run.settled()

    assert row.status == ReportRunStatus.ERROR
    assert row.reason == "the sandbox is unreachable"
    assert run.job_done()


async def test_a_worker_without_exec_settles_the_run_error_without_running(
    engine_db: Session,
) -> None:
    run = _make(engine_db, "print('never')")

    async with _worker(with_exec=False):
        row = await run.settled()

    assert row.status == ReportRunStatus.ERROR
    assert row.reason == "Code execution is disabled on this instance."
    assert row.cell_index in (None, 0)
    assert run.job_done()


async def test_a_second_attempt_settles_error_without_running(
    engine_db: Session,
) -> None:
    run = _make(engine_db, "print('never')")
    job = engine_db.query(Job).filter_by(kind="cell_run", ref_id=run.id).one()
    job.attempts = 1  # the claim below makes it the second
    engine_db.commit()

    async with _worker():
        row = await run.settled()

    assert row.status == ReportRunStatus.ERROR
    assert row.reason == "The execution host stopped reporting this run"
    assert row.cell_index in (None, 0)
    assert run.job_done()
