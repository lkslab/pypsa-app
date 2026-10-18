"""The worker side of a report cell run: `begin_cell_run` rebuilds its request from
the row, and `CellRunSink` folds the driver's events onto the row and sidecar."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend import jobs
from pypsa_app.backend.claims import db_now
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import (
    read_report_outputs,
    write_report_outputs,
)
from pypsa_app.backend.models import (
    Job,
    Project,
    Report,
    ReportCellRun,
    ReportRunStatus,
)
from pypsa_app.backend.services.reports import cell_runs
from pypsa_app.backend.services.reports.cell_runs import begin_cell_run
from pypsa_app.backend.services.reports.run_sink import CellRunSink
from tests.helpers.users import add_project, add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

TOTAL = 3
EXEC = {
    "python": "python3",
    "timeout": 30,
    "output_cap": 4096,
    "default_repo_url": "http://repo",
    "dryrun_timeout": 300,
    "report_run_timeout": 600,
}
CELLS = [{"index": i, "hash": f"h{i}", "code": f"x = {i}"} for i in range(TOTAL)]


class _Run:
    """A running report cell run with its open job and sidecar."""

    def __init__(self, db: Session, *, sidecar: bool = True) -> None:
        self.user = add_user(db)
        self.project: Project = add_project(db, self.user)
        report = Report(project_id=self.project.id, name="r")
        db.add(report)
        db.commit()
        self.report_id = report.id
        row = ReportCellRun(
            report_id=self.report_id,
            status=ReportRunStatus.RUNNING,
            total=TOTAL,
            cells=CELLS,
            heartbeat_at=db_now(-timedelta(seconds=20)),
        )
        db.add(row)
        db.flush()
        jobs.enqueue(db, "cell_run", row.id, group_key=f"report:{self.report_id}")
        db.commit()
        self.id = row.id
        if sidecar:
            write_report_outputs(
                self.project,
                self.report_id,
                {"cells": [{"hash": "old", "outputs": []} for _ in range(TOTAL)]},
            )

    def row(self) -> ReportCellRun:
        with new_session() as db:
            row = db.get(ReportCellRun, self.id)
            assert row is not None
            db.expunge(row)
            return row

    def job(self) -> Job:
        with new_session() as db:
            job = db.query(Job).filter_by(kind="cell_run", ref_id=self.id).one()
            db.expunge(job)
            return job

    def cells(self) -> list[dict[str, Any]]:
        sidecar = read_report_outputs(self.project, self.report_id)
        assert sidecar is not None
        return sidecar["cells"]

    def sink(self) -> CellRunSink:
        return CellRunSink(self.id, self.report_id)


@pytest.fixture(autouse=True)
def _app(app_factory) -> None:
    """The app's data dir, where the sidecar and project dirs live."""
    app_factory()


@pytest.fixture
def run(engine_db: Session) -> _Run:
    return _Run(engine_db)


@pytest.fixture(autouse=True)
def _exec_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cell_runs, "exec_payload", lambda: dict(EXEC))


def _cell(index: int, hash_: str = "h", out: str = "x") -> dict[str, Any]:
    return {"index": index, "hash": hash_, "outputs": [{"type": "stream", "text": out}]}


# CellRunSink.put


async def test_started_and_cell_events_land_on_the_row_and_sidecar(run: _Run) -> None:
    sink = run.sink()

    assert await sink.put("started", {"index": 0}) is True
    assert await sink.put("cell", _cell(0, "h0", "a")) is True

    row = run.row()
    assert (row.current, row.cell_index) == (0, 1)
    assert row.status == ReportRunStatus.RUNNING
    assert run.cells()[0] == {
        "hash": "h0",
        "outputs": [{"type": "stream", "text": "a"}],
    }
    assert run.cells()[1] == {"hash": "old", "outputs": []}


async def test_a_put_refreshes_the_heartbeat(run: _Run) -> None:
    before = run.row().heartbeat_at

    await run.sink().put("started", {"index": 0})

    assert run.row().heartbeat_at > before


async def test_an_out_of_range_index_is_ignored(run: _Run) -> None:
    sink = run.sink()

    assert await sink.put("cell", _cell(TOTAL)) is True
    assert await sink.put("started", {"index": -1}) is True

    row = run.row()
    assert (row.current, row.cell_index) == (None, 0)
    assert run.cells() == [{"hash": "old", "outputs": []}] * TOTAL


async def test_unknown_events_are_ignored(run: _Run) -> None:
    assert await run.sink().put("figure", {"index": 0}) is True

    assert run.row().status == ReportRunStatus.RUNNING


async def test_end_settles_the_row_and_a_later_put_reports_false(run: _Run) -> None:
    sink = run.sink()

    assert await sink.put("end", {"outcome": "done"}) is True

    row = run.row()
    assert row.status == ReportRunStatus.DONE
    assert row.finished_at is not None
    assert row.reason is None
    assert await sink.put("cell", _cell(0)) is False
    assert run.cells()[0] == {"hash": "old", "outputs": []}


@pytest.mark.parametrize(
    ("data", "status", "reason"),
    [
        (
            {"outcome": "timeout", "detail": "too slow"},
            ReportRunStatus.TIMEOUT,
            "too slow",
        ),
        ({"outcome": "error", "detail": "x" * 900}, ReportRunStatus.ERROR, "x" * 500),
        ({"outcome": 7}, ReportRunStatus.ERROR, None),
        ({"outcome": "done", "detail": 5}, ReportRunStatus.DONE, None),
    ],
    ids=["timeout", "long-detail", "non-string-outcome", "non-string-detail"],
)
async def test_end_maps_outcome_and_detail(
    run: _Run, data: dict[str, Any], status: ReportRunStatus, reason: str | None
) -> None:
    await run.sink().put("end", data)

    row = run.row()
    assert (row.status, row.reason) == (status, reason)


async def test_a_deleted_row_reports_false(engine_db: Session, run: _Run) -> None:
    engine_db.delete(engine_db.get(ReportCellRun, run.id))
    engine_db.commit()

    assert await run.sink().put("started", {"index": 0}) is False


async def test_a_gone_run_closes_its_job(engine_db: Session, run: _Run) -> None:
    row = engine_db.get(ReportCellRun, run.id)
    assert row is not None
    row.status = ReportRunStatus.STOPPED
    engine_db.commit()
    assert run.job().done_at is None

    assert await run.sink().put("started", {"index": 0}) is False

    assert run.job().done_at is not None


async def test_a_missing_sidecar_is_not_recreated_and_warns(
    engine_db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    run = _Run(engine_db, sidecar=False)

    with caplog.at_level(logging.WARNING):
        assert await run.sink().put("cell", _cell(0)) is True

    assert read_report_outputs(run.project, run.report_id) is None
    assert run.row().cell_index == 1
    assert any("sidecar is missing" in r.message for r in caplog.records)


async def test_a_cell_beyond_the_sidecar_warns(
    engine_db: Session, run: _Run, caplog: pytest.LogCaptureFixture
) -> None:
    write_report_outputs(
        run.project, run.report_id, {"cells": [{"hash": "o", "outputs": []}]}
    )

    with caplog.at_level(logging.WARNING):
        await run.sink().put("cell", _cell(2))

    assert any("beyond the sidecar" in r.message for r in caplog.records)
    assert run.cells() == [{"hash": "o", "outputs": []}]


# CellRunSink.finish


async def test_finish_cancelled_settles_stopped_and_closes_the_job(run: _Run) -> None:
    await run.sink().finish("cancelled")

    row = run.row()
    assert row.status == ReportRunStatus.STOPPED
    assert row.finished_at is not None
    assert run.job().done_at is not None


@pytest.mark.parametrize("outcome", ["complete", "error", "interrupted"])
async def test_finish_without_an_end_settles_error(run: _Run, outcome: str) -> None:
    await run.sink().finish(outcome)

    row = run.row()
    assert row.status == ReportRunStatus.ERROR
    assert row.reason == "The run ended without reporting an outcome"
    assert run.job().done_at is not None


async def test_finish_leaves_an_end_settled_row_alone_and_closes_the_job(
    run: _Run,
) -> None:
    sink = run.sink()
    await sink.put("end", {"outcome": "done"})

    await sink.finish("complete")

    assert run.row().status == ReportRunStatus.DONE
    assert run.job().done_at is not None


# begin_cell_run


def test_begin_rebuilds_the_request_from_the_row(run: _Run) -> None:
    begun = begin_cell_run(run.id)

    assert begun is not None
    assert begun.report_id == run.report_id
    request = begun.request
    assert [c.model_dump() for c in request.cells] == CELLS
    assert request.exec.python == "python3"
    assert request.project.project_id == str(run.project.id)
    assert request.project.live_run_id is None
    assert run.job().done_at is None
    assert run.row().status == ReportRunStatus.RUNNING


def test_begin_carries_the_live_run_of_the_project(
    engine_db: Session, run: _Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cell_runs, "live_run_id", lambda _db, _pid: "run-1")

    begun = begin_cell_run(run.id)

    assert begun is not None
    assert begun.request.project.live_run_id == "run-1"


@pytest.mark.parametrize(
    "status",
    [ReportRunStatus.DONE, ReportRunStatus.STOPPED, ReportRunStatus.SUPERSEDED],
)
def test_begin_on_a_settled_row_closes_the_job(
    engine_db: Session, run: _Run, status: ReportRunStatus
) -> None:
    row = engine_db.get(ReportCellRun, run.id)
    assert row is not None
    row.status = status
    engine_db.commit()

    assert begin_cell_run(run.id) is None

    assert run.job().done_at is not None
    assert run.row().status == status


def test_begin_on_a_second_attempt_settles_error_and_closes_the_job(
    engine_db: Session, run: _Run
) -> None:
    job = engine_db.query(Job).filter_by(kind="cell_run", ref_id=run.id).one()
    job.attempts = 2
    engine_db.commit()

    assert begin_cell_run(run.id) is None

    row = run.row()
    assert row.status == ReportRunStatus.ERROR
    assert row.reason == "The execution host stopped reporting this run"
    assert row.finished_at is not None
    assert run.job().done_at is not None


def test_begin_on_a_first_attempt_runs(engine_db: Session, run: _Run) -> None:
    job = engine_db.query(Job).filter_by(kind="cell_run", ref_id=run.id).one()
    job.attempts = 1
    engine_db.commit()

    assert begin_cell_run(run.id) is not None


def test_begin_on_a_deleted_row_closes_the_job(engine_db: Session, run: _Run) -> None:
    job_ref = run.id
    engine_db.delete(engine_db.get(ReportCellRun, run.id))
    engine_db.commit()

    assert begin_cell_run(job_ref) is None

    engine_db.expire_all()
    assert engine_db.query(Job).filter_by(ref_id=job_ref).one().done_at is not None


def test_begin_with_exec_off_settles_error(
    run: _Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cell_runs, "exec_payload", lambda: None)

    assert begin_cell_run(run.id) is None

    row = run.row()
    assert row.status == ReportRunStatus.ERROR
    assert "disabled" in (row.reason or "")
    assert run.job().done_at is not None
