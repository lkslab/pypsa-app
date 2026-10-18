"""Push ingestion for report cell runs: the api's half of a detached agent job."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select, update

from agent_contract.schemas import PushAck, PushBatch
from pypsa_app.backend.claims import db_now
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import ReportCellRun, ReportRunStatus
from pypsa_app.backend.services.reports.run_sink import (
    NO_OUTCOME_REASON,
    fold_event,
    write_cells,
)

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.engine import CursorResult

logger = logging.getLogger(__name__)


class ReportRunGoneError(DomainError):
    """Refused: the run's row no longer exists, so the agent stops pushing."""

    status_code = 410

    def __init__(self) -> None:
        super().__init__("Report run not found")


def ingest_report_push(
    report_id: uuid.UUID, run_id: uuid.UUID, batch: PushBatch
) -> PushAck:
    """Take one pushed batch of a report run: heartbeat, fold, settle, ack.

    A settled row acks with ``cancel``, and a gap in seqs is acked at the old seq.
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
            fold_event(row, event.event, event.data, cells)

        if cells:
            write_cells(db, row, cells)

        if batch.final is not None and row.status == ReportRunStatus.RUNNING:
            if batch.final == "cancelled":
                row.status = ReportRunStatus.STOPPED
            else:
                row.status = ReportRunStatus.ERROR
                row.reason = NO_OUTCOME_REASON
            row.finished_at = db_now()

        row.acked_seq = max(acked, last_seq)
        ack = PushAck(
            acked_seq=row.acked_seq, cancel=row.status != ReportRunStatus.RUNNING
        )
        db.commit()
        return ack
