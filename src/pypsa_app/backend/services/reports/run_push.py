"""Push ingestion for report cell runs: the api's half of a detached agent job.

The agent pushes numbered cell events. ``ingest_report_push`` heartbeats the
run row, folds the events above ``acked_seq`` into the row (``current``,
``cell_index``, the settle) and the report's sidecar (the cell outputs), and
answers with the ack. A settled row is the cancel signal: its pushes are
dropped and acked with ``cancel``. The sidecar is ``{"cells": [...]}``.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select, update

from agent_contract.schemas import PushAck, PushBatch
from pypsa_app.backend.claims import db_now
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import read_report_outputs, write_report_outputs
from pypsa_app.backend.models import Report, ReportCellRun, ReportRunStatus

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_OUTCOMES = {
    "done": ReportRunStatus.DONE,
    "error": ReportRunStatus.ERROR,
    "timeout": ReportRunStatus.TIMEOUT,
}
_REASON_MAX = 500
_NO_OUTCOME_REASON = "The run ended without reporting an outcome"


class ReportRunGoneError(DomainError):
    """Refused: the run's row no longer exists, so the agent stops pushing."""

    status_code = 410

    def __init__(self) -> None:
        super().__init__("Report run not found")


def _write_cells(
    db: Session, row: ReportCellRun, updates: dict[int, dict[str, Any]]
) -> None:
    """Merge ``updates`` into the sidecar's cells, under the row lock. A
    missing sidecar is not recreated: the report or its project went away."""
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


def ingest_report_push(
    report_id: uuid.UUID, run_id: uuid.UUID, batch: PushBatch
) -> PushAck:
    """Take one pushed batch of a report run: heartbeat, fold, settle, ack.

    Raises ``ReportRunGoneError`` when the row is gone or belongs to another
    report. A settled row drops the events and acks with ``cancel``. A batch
    starting past ``acked_seq + 1`` is a gap: acked at the old seq, nothing
    folded.
    """
    last_seq = batch.events[-1].seq if batch.events else 0
    with new_session() as db:
        # The guarded write fences first: it takes the row lock before any read.
        fenced = cast(
            "CursorResult[Any]",
            db.execute(
                update(ReportCellRun)
                .where(
                    ReportCellRun.id == run_id,
                    ReportCellRun.report_id == report_id,
                    ReportCellRun.status == ReportRunStatus.RUNNING,
                )
                .values(heartbeat_at=db_now())
            ),
        ).rowcount
        row = db.scalars(
            select(ReportCellRun).where(
                ReportCellRun.id == run_id, ReportCellRun.report_id == report_id
            )
        ).one_or_none()
        if row is None:
            db.rollback()
            raise ReportRunGoneError
        if not fenced:
            db.rollback()
            return PushAck(acked_seq=max(row.acked_seq, last_seq), cancel=True)

        acked = row.acked_seq
        if batch.events and batch.events[0].seq > acked + 1:
            db.commit()
            return PushAck(acked_seq=acked, cancel=False)

        cells: dict[int, dict[str, Any]] = {}
        for event in (e for e in batch.events if e.seq > acked):
            data = event.data
            if row.status != ReportRunStatus.RUNNING:
                break
            raw_index = data.get("index")
            index = (
                raw_index
                if isinstance(raw_index, int) and 0 <= raw_index < row.total
                else None
            )
            if event.event == "started" and index is not None:
                row.current = index
            elif event.event == "cell" and index is not None:
                cells[index] = {
                    "hash": data.get("hash", ""),
                    "outputs": data.get("outputs", []),
                }
                row.cell_index = index + 1
            elif event.event == "end":
                outcome = data.get("outcome")
                detail = data.get("detail")
                row.status = (
                    _OUTCOMES.get(outcome, ReportRunStatus.ERROR)
                    if isinstance(outcome, str)
                    else ReportRunStatus.ERROR
                )
                row.reason = detail[:_REASON_MAX] if isinstance(detail, str) else None
                row.finished_at = db_now()

        if cells:
            _write_cells(db, row, cells)

        if batch.final is not None and row.status == ReportRunStatus.RUNNING:
            if batch.final == "cancelled":
                row.status = ReportRunStatus.STOPPED
            else:
                row.status = ReportRunStatus.ERROR
                row.reason = _NO_OUTCOME_REASON
            row.finished_at = db_now()

        row.acked_seq = max(acked, last_seq)
        ack = PushAck(
            acked_seq=row.acked_seq, cancel=row.status != ReportRunStatus.RUNNING
        )
        db.commit()
        return ack
