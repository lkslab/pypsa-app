"""The in-process half of a report cell run: fold the driver's events into its row.

``CellRunSink`` takes the events ``run_cells`` yields (``CellStarted``,
``CellResult``, ``CellRunEnd``), lands them on the run row and the outputs
sidecar, and settles the row with its job on ``finish``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Literal, assert_never, cast

from sqlalchemy import select, update

from pypsa_app.backend import jobs
from pypsa_app.backend.claims import db_now
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import read_report_outputs, write_report_outputs
from pypsa_app.backend.models import Report, ReportCellRun, ReportRunStatus
from runner.percall.cell_events import CellEvent, CellResult, CellRunEnd, CellStarted

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

OUTCOMES = {
    "done": ReportRunStatus.DONE,
    "error": ReportRunStatus.ERROR,
    "timeout": ReportRunStatus.TIMEOUT,
}
REASON_MAX = 500
NO_OUTCOME_REASON = "The run ended without reporting an outcome"


def write_cells(
    db: Session, row: ReportCellRun, updates: dict[int, dict[str, Any]]
) -> None:
    """Merge ``updates`` into the sidecar's cells, never recreating the sidecar."""
    report = db.get(Report, row.report_id)
    sidecar = (
        read_report_outputs(report.project, report.id) if report is not None else None
    )
    if report is None or sidecar is None:
        logger.warning(
            "Report run %s sidecar is missing, cell outputs dropped",
            row.id,
            extra={"run_id": str(row.id), "report_id": str(row.report_id)},
        )
        return
    cells = list(sidecar.get("cells") or [])
    for index, entry in updates.items():
        if index < len(cells):
            cells[index] = entry
        else:
            logger.warning(
                "Report run %s cell %d is beyond the sidecar's %d cells, dropped",
                row.id,
                index,
                len(cells),
                extra={"run_id": str(row.id), "report_id": str(row.report_id)},
            )
    write_report_outputs(report.project, report.id, {"cells": cells})


def fold_event(
    row: ReportCellRun, event: CellEvent, cells: dict[int, dict[str, Any]]
) -> None:
    """Apply one cell-run event to ``row``, collecting a result's outputs in ``cells``.

    Does nothing once the row has left RUNNING.
    """
    if row.status != ReportRunStatus.RUNNING:
        return
    match event:
        case CellStarted(index=index):
            if 0 <= index < row.total:
                row.current = index
        case CellResult(index=index, hash=hash_, outputs=outputs):
            if 0 <= index < row.total:
                cells[index] = {"hash": hash_, "outputs": outputs}
                row.cell_index = index + 1
        case CellRunEnd(outcome=outcome, detail=detail):
            row.status = OUTCOMES[outcome]
            row.reason = detail[:REASON_MAX] if detail is not None else None
            row.finished_at = db_now()
        case _:
            assert_never(event)


class CellRunSink:
    """Persists one cell run's events until ``finish`` settles the row and its job."""

    def __init__(self, run_id: uuid.UUID, report_id: uuid.UUID) -> None:
        self._run_id = run_id
        self._report_id = report_id

    async def put(self, event: CellStarted | CellResult) -> bool:
        """Fold one event into the row. False when the row is gone or not running."""
        return await asyncio.to_thread(self._put, event)

    async def put_end(self, end: CellRunEnd) -> bool:
        """Fold the run's end onto the row, settling its status and reason."""
        return await asyncio.to_thread(self._put, end)

    def _put(self, event: CellEvent) -> bool:
        with new_session() as db:
            # The guarded write takes the row lock before any read.
            fenced = cast(
                "CursorResult[Any]",
                db.execute(
                    update(ReportCellRun)
                    .where(
                        ReportCellRun.id == self._run_id,
                        ReportCellRun.report_id == self._report_id,
                        ReportCellRun.status == ReportRunStatus.RUNNING,
                    )
                    .values(cell_index=ReportCellRun.cell_index)
                ),
            ).rowcount
            if not fenced:
                # Gone or settled elsewhere: the run is over, its job still closes.
                db.rollback()
                jobs.mark_done(db, "cell_run", self._run_id)
                db.commit()
                return False
            row = db.scalars(
                select(ReportCellRun).where(ReportCellRun.id == self._run_id)
            ).one()
            cells: dict[int, dict[str, Any]] = {}
            fold_event(row, event, cells)
            if cells:
                write_cells(db, row, cells)
            db.commit()
            return True

    async def finish(self, outcome: Literal["cancelled", "error"]) -> None:
        """Settle a running row (STOPPED if ``cancelled``, else ERROR) and its job."""
        await asyncio.to_thread(self._finish, outcome)

    def _finish(self, outcome: Literal["cancelled", "error"]) -> None:
        with new_session() as db:
            stopped = outcome == "cancelled"
            status = ReportRunStatus.STOPPED if stopped else ReportRunStatus.ERROR
            db.execute(
                update(ReportCellRun)
                .where(
                    ReportCellRun.id == self._run_id,
                    ReportCellRun.status == ReportRunStatus.RUNNING,
                )
                .values(
                    status=status,
                    reason=None if stopped else NO_OUTCOME_REASON,
                    finished_at=db_now(),
                )
            )
            jobs.mark_done(db, "cell_run", self._run_id)
            db.commit()
