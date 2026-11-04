"""The worker side of a report cell run: `begin_cell_run` rebuilds its request from
the rows, and `CellRunSink` folds the driver's events onto the run and cell rows."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Job,
    Project,
    Report,
    ReportCell,
    ReportCellRun,
    ReportRunStatus,
    RunStatus,
)
from pypsa_app.backend.services.reports import runs
from pypsa_app.backend.services.reports.cell_events import (
    CellResult,
    CellRunEnd,
    CellStarted,
)
from pypsa_app.backend.services.reports.run_sink import CellRunSink
from pypsa_app.backend.services.reports.runs import begin_cell_run
from tests.helpers.reports import EXEC
from tests.helpers.users import add_project, add_user
from tests.helpers.workdir import add_live_run

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

TOTAL = 3
OLD = {"hash": "old", "outputs": [], "stale": True}
CELLS = [{"index": i, "hash": f"h{i}", "code": f"x = {i}"} for i in range(TOTAL)]


class _Run:
    """A running report cell run with its open job and ``rows`` stale cell rows."""

    def __init__(self, db: Session, *, rows: int = TOTAL) -> None:
        self.user = add_user(db)
        self.project: Project = add_project(db, self.user)
        report = Report(project_id=self.project.id, name="r")
        report.cells = [
            ReportCell(position=c["index"], hash="old", code=c["code"], stale=True)
            for c in CELLS[:rows]
        ]
        db.add(report)
        db.commit()
        self.report_id = report.id
        row = ReportCellRun(
            report_id=self.report_id,
            status=ReportRunStatus.RUNNING,
            total=TOTAL,
        )
        db.add(row)
        db.flush()
        jobs.enqueue(db, "cell_run", row.id, group_key=f"report:{self.report_id}")
        db.commit()
        self.id = row.id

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
        with new_session() as db:
            return [
                {"hash": c.hash, "outputs": c.outputs, "stale": c.stale}
                for c in db.query(ReportCell)
                .filter_by(report_id=self.report_id)
                .order_by(ReportCell.position)
            ]

    def sink(self) -> CellRunSink:
        return CellRunSink(self.id, self.report_id)


@pytest.fixture(autouse=True)
def _app(app_factory) -> None:
    """The app's data dir, where the project dirs live."""
    app_factory()


@pytest.fixture
def run(engine_db: Session) -> _Run:
    return _Run(engine_db)


@pytest.fixture(autouse=True)
def _exec_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runs, "exec_payload", lambda: dict(EXEC))


def _cell(index: int, hash_: str = "h", out: str = "x") -> CellResult:
    return CellResult(
        index=index,
        hash=hash_,
        ok=True,
        outputs=[{"type": "stream", "text": out}],
    )


# CellRunSink.put


async def test_started_and_cell_events_land_on_the_rows(run: _Run) -> None:
    sink = run.sink()

    assert await sink.put(CellStarted(index=0, hash="h0")) is True
    assert await sink.put(_cell(0, "h0", "a")) is True

    row = run.row()
    assert (row.current, row.cell_index) == (0, 1)
    assert row.status == ReportRunStatus.RUNNING
    assert run.cells()[0] == {
        "hash": "h0",
        "outputs": [{"type": "stream", "text": "a"}],
        "stale": False,
    }
    assert run.cells()[1] == OLD


async def test_an_out_of_range_index_is_ignored(run: _Run) -> None:
    sink = run.sink()

    assert await sink.put(_cell(TOTAL)) is True
    assert await sink.put(CellStarted(index=-1, hash="h")) is True

    row = run.row()
    assert (row.current, row.cell_index) == (None, 0)
    assert run.cells() == [OLD] * TOTAL


async def test_end_settles_the_row_and_a_later_put_reports_false(run: _Run) -> None:
    sink = run.sink()

    await sink.put_end(CellRunEnd(outcome="done", detail=None))

    row = run.row()
    assert row.status == ReportRunStatus.DONE
    assert row.finished_at is not None
    assert row.reason is None
    assert await sink.put(_cell(0)) is False
    assert run.cells()[0] == OLD


@pytest.mark.parametrize(
    ("end", "status", "reason"),
    [
        (
            CellRunEnd(outcome="timeout", detail="too slow"),
            ReportRunStatus.TIMEOUT,
            "too slow",
        ),
        (
            CellRunEnd(outcome="error", detail="x" * 900),
            ReportRunStatus.ERROR,
            "x" * 500,
        ),
        (CellRunEnd(outcome="error", detail=None), ReportRunStatus.ERROR, None),
        (CellRunEnd(outcome="done", detail=None), ReportRunStatus.DONE, None),
    ],
    ids=["timeout", "long-detail", "error-no-detail", "done"],
)
async def test_end_maps_outcome_and_detail(
    run: _Run, end: CellRunEnd, status: ReportRunStatus, reason: str | None
) -> None:
    await run.sink().put_end(end)

    row = run.row()
    assert (row.status, row.reason) == (status, reason)


async def test_a_deleted_row_reports_false(engine_db: Session, run: _Run) -> None:
    engine_db.delete(engine_db.get(ReportCellRun, run.id))
    engine_db.commit()

    assert await run.sink().put(CellStarted(index=0, hash="h0")) is False


async def test_a_put_on_a_gone_row_sets_gone(engine_db: Session, run: _Run) -> None:
    engine_db.delete(engine_db.get(ReportCellRun, run.id))
    engine_db.commit()
    sink = run.sink()
    assert not sink.gone.is_set()

    assert await sink.put(CellStarted(index=0, hash="h0")) is False

    assert sink.gone.is_set()


async def test_a_gone_run_closes_its_job(engine_db: Session, run: _Run) -> None:
    row = engine_db.get(ReportCellRun, run.id)
    assert row is not None
    row.status = ReportRunStatus.STOPPED
    engine_db.commit()
    assert run.job().done_at is None

    assert await run.sink().put(CellStarted(index=0, hash="h0")) is False

    assert run.job().done_at is not None


async def test_a_cell_beyond_the_rows_warns_and_is_dropped(
    engine_db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    run = _Run(engine_db, rows=1)

    with caplog.at_level(logging.WARNING):
        assert await run.sink().put(_cell(2)) is True

    assert any("beyond the report's cells" in r.message for r in caplog.records)
    assert run.row().cell_index == 3
    assert run.cells() == [OLD]


# CellRunSink.finish


async def test_finish_cancelled_settles_stopped_and_closes_the_job(run: _Run) -> None:
    await run.sink().finish("cancelled")

    row = run.row()
    assert row.status == ReportRunStatus.STOPPED
    assert row.finished_at is not None
    assert run.job().done_at is not None


async def test_finish_without_an_end_settles_error(run: _Run) -> None:
    await run.sink().finish("error")

    row = run.row()
    assert row.status == ReportRunStatus.ERROR
    assert row.reason == "The run ended without reporting an outcome"
    assert run.job().done_at is not None


async def test_finish_leaves_an_end_settled_row_alone_and_closes_the_job(
    run: _Run,
) -> None:
    sink = run.sink()
    await sink.put_end(CellRunEnd(outcome="done", detail=None))

    await sink.finish("error")

    assert run.row().status == ReportRunStatus.DONE
    assert run.job().done_at is not None


# begin_cell_run


def test_begin_rebuilds_the_request_from_the_row(run: _Run) -> None:
    begun = begin_cell_run(run.id)

    assert begun is not None
    assert begun.report_id == run.report_id
    request = begun.request
    assert [c.model_dump() for c in request.cells] == [
        {**c, "hash": "old"} for c in CELLS
    ]
    assert request.exec.python == "python3"
    assert request.project.project_id == str(run.project.id)
    assert request.workdir_readonly is False
    assert run.job().done_at is None
    assert run.row().status == ReportRunStatus.RUNNING


def test_begin_runs_only_the_cells_within_the_runs_total(
    engine_db: Session, run: _Run
) -> None:
    row = engine_db.get(ReportCellRun, run.id)
    assert row is not None
    row.total = 2
    engine_db.commit()

    begun = begin_cell_run(run.id)

    assert begun is not None
    assert [c.index for c in begun.request.cells] == [0, 1]


def test_begin_without_cell_rows_errors_the_run(engine_db: Session) -> None:
    run = _Run(engine_db, rows=0)

    assert begin_cell_run(run.id) is None

    row = run.row()
    assert row.status == ReportRunStatus.ERROR
    assert row.reason == "The run has no report or cells left to run"
    assert run.job().done_at is not None


def test_begin_marks_the_workdir_readonly_with_a_live_run(
    engine_db: Session, run: _Run
) -> None:
    add_live_run(engine_db, run.project, RunStatus.RUNNING)

    begun = begin_cell_run(run.id)

    assert begun is not None
    assert begun.request.workdir_readonly is True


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
    monkeypatch.setattr(runs, "exec_payload", lambda: None)

    assert begin_cell_run(run.id) is None

    row = run.row()
    assert row.status == ReportRunStatus.ERROR
    assert "disabled" in (row.reason or "")
    assert run.job().done_at is not None
