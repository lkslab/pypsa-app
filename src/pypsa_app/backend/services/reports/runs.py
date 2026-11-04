"""Report cell runs: the run rows and the entry points that start, stop and reap them.

Lock order: `document.lock_report` first, then run rows. `start_run`,
`clear_outputs`, `document.delete_report` and the project cascade take both in
that order. `stop_run`, the reaper and the worker's `CellRunSink` touch run
rows alone and take no report lock, so no writer holds the two the other way
round.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from pypsa_app.backend import jobs
from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.errors import (
    ConflictError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    Job,
    Project,
    ProjectRole,
    Report,
    ReportCell,
    ReportCellRun,
    ReportRunStatus,
)
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.exec import ExecConfig, ExecProject, ProjectNetworkInfo
from pypsa_app.backend.schemas.report import ReportOutputs, ReportRun
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.execution.view import exec_payload
from pypsa_app.backend.services.networks.scan import ready_networks
from pypsa_app.backend.services.reports import cells, document
from pypsa_app.backend.services.reports.cell_run import CellRunRequest, CellSpec
from pypsa_app.backend.services.reports.run_sink import REASON_MAX
from pypsa_app.backend.services.runs.live import live_run
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import project_dir

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access

logger = logging.getLogger(__name__)

# Added to `report_run_job_timeout`: past it a run times out despite a live lease.
REPORT_RUN_BACKSTOP_SLACK = timedelta(seconds=120)

_TIMEOUT_REASON = "The run exceeded its time limit"
_STALE_REASON = "The execution host stopped reporting this run"


_EXEC_DISABLED_REASON = "Report cell execution is disabled on this deployment"


def _run_of(row: ReportCellRun) -> ReportRun:
    return ReportRun(
        state=row.status.value,
        started=row.created_at,
        finished=row.finished_at,
        total=row.total,
        index=row.cell_index,
        reason=row.reason,
        current=row.current,
        cancelling=row.cancelling,
    )


def load_outputs(db: Session, report: Report) -> ReportOutputs:
    """The newest run's row plus the report's cell rows, `run` None without a row."""
    row = db.scalars(
        select(ReportCellRun)
        .where(ReportCellRun.report_id == report.id)
        .order_by(
            (ReportCellRun.status == ReportRunStatus.RUNNING).desc(),
            ReportCellRun.created_at.desc(),
        )
        .limit(1)
    ).first()
    return ReportOutputs(
        run=_run_of(row) if row is not None else None,
        cells=cells.read_cells(db, report.id),
    )


def _stop_running(
    db: Session,
    report_id: uuid.UUID,
    *,
    status: ReportRunStatus,
    settle_held: bool = False,
) -> None:
    """End the report's running row, flagging its job to cancel.

    A job no worker holds closes at once and its row settles at ``status``. A held
    job is left to its worker to settle, unless ``settle_held`` settles the row now.
    The caller commits.
    """
    running = db.scalars(
        select(ReportCellRun.id).where(
            ReportCellRun.report_id == report_id,
            ReportCellRun.status == ReportRunStatus.RUNNING,
        )
    ).all()
    for run_id in running:
        target = jobs.request_cancel(db, "cell_run", run_id)
        if target.held and not settle_held:
            continue
        db.execute(
            update(ReportCellRun)
            .where(
                ReportCellRun.id == run_id,
                ReportCellRun.status == ReportRunStatus.RUNNING,
            )
            .values(status=status, finished_at=db_now())
        )
        if not target.held:
            jobs.mark_done(db, "cell_run", run_id)


def _cell_request(
    db: Session,
    project: Project,
    cells: list[dict[str, Any]],
    payload_exec: dict[str, Any],
) -> CellRunRequest:
    with new_session() as scan_db:
        networks = [
            {"path": e.path, "name": e.name} for e in ready_networks(scan_db, project)
        ]
    return CellRunRequest(
        cells=[CellSpec.model_validate(c) for c in cells],
        exec=ExecConfig.model_validate(payload_exec),
        project=ExecProject(
            project_id=str(project.id),
            workdir=str(project_dir(project)),
            networks=[ProjectNetworkInfo.model_validate(n) for n in networks],
        ),
        workdir_readonly=live_run(db, project) is not None,
    )


@dataclass(frozen=True)
class BegunCellRun:
    """A claimed cell run: the report it belongs to and what to run."""

    report_id: uuid.UUID
    request: CellRunRequest


def begin_cell_run(run_id: uuid.UUID) -> BegunCellRun | None:
    """Claim ``run_id``'s cell run for the worker, rebuilding its request from the row.

    None when there is nothing to run, the job marked done. A second attempt
    settles the row ERROR, since a cell run is never re-run.
    """
    with new_session() as db:
        row = db.get(ReportCellRun, run_id)
        job = jobs.open_job(db, "cell_run", run_id)
        reason: str | None = None
        if row is None or row.status != ReportRunStatus.RUNNING:
            pass
        elif job is not None and job.attempts > 1:
            reason = _STALE_REASON
        elif (payload_exec := exec_payload()) is None:
            reason = _EXEC_DISABLED_REASON
        else:
            report = db.get(Report, row.report_id)
            specs = [
                {"index": c.position, "hash": c.hash, "code": c.code}
                for c in db.scalars(
                    select(ReportCell)
                    .where(
                        ReportCell.report_id == row.report_id,
                        ReportCell.position < row.total,
                    )
                    .order_by(ReportCell.position)
                )
            ]
            if report is not None and specs:
                return BegunCellRun(
                    report.id,
                    _cell_request(db, report.project, specs, payload_exec),
                )
            reason = "The run has no report or cells left to run"
        if reason is not None:
            db.execute(
                update(ReportCellRun)
                .where(
                    ReportCellRun.id == run_id,
                    ReportCellRun.status == ReportRunStatus.RUNNING,
                )
                .values(
                    status=ReportRunStatus.ERROR,
                    reason=reason[:REASON_MAX],
                    finished_at=db_now(),
                )
            )
        jobs.mark_done(db, "cell_run", run_id)
        db.commit()
        return None


# ── entry points ─────────────────────────────────────────────────────────────
def start_run(
    db: Session, access: Access, report: Report, upto: int | None
) -> ReportRun:
    """Start a fresh run up to cell `upto` (all when None), superseding any running one.

    Inserts the row and its `cell_run` job and commits. The guarded write on the
    report row fences, so starts on one report serialise.
    """
    require(access, ProjectRole.EDITOR)
    if exec_payload() is None:
        raise UnavailableError(_EXEC_DISABLED_REASON)
    report_id = report.id
    report = document.lock_and_refresh(db, report)

    specs = cells.extract_cells(report.markdown)
    if not specs:
        msg = "This report has no python cells to run"
        raise UnprocessableError(msg)
    if upto is not None and not (0 <= upto < len(specs)):
        msg = f"upto={upto} is out of range for {len(specs)} cell(s)"
        raise UnprocessableError(msg)
    total = (upto + 1) if upto is not None else len(specs)

    db.execute(
        delete(ReportCellRun).where(
            ReportCellRun.report_id == report_id,
            ReportCellRun.status != ReportRunStatus.RUNNING,
        )
    )
    # The old run leaves RUNNING now so the one-running-row index admits the new row.
    _stop_running(db, report_id, status=ReportRunStatus.SUPERSEDED, settle_held=True)
    run_id = uuid.uuid4()
    row = ReportCellRun(
        id=run_id,
        report_id=report_id,
        status=ReportRunStatus.RUNNING,
        total=total,
        # The db clock, like the reaper's comparisons.
        created_at=db_now(),
    )
    db.add(row)
    jobs.enqueue(db, "cell_run", run_id, group_key=f"report:{report_id}")
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        msg = "Another run just started on this report"
        raise ConflictError(msg) from None
    db.refresh(row)

    cells.seed_cells(db, report, specs)
    run = _run_of(row)
    db.commit()
    return run


def stop_run(db: Session, access: Access, report: Report) -> ReportOutputs:
    """Stop `report`'s running run, a no-op when nothing is running.

    A run on a held job stays running, `cancelling`, until its worker settles it.
    """
    require(access, ProjectRole.EDITOR)
    _stop_running(db, report.id, status=ReportRunStatus.STOPPED)
    db.commit()
    return load_outputs(db, report)


def clear_outputs(db: Session, access: Access, report: Report) -> MessageResponse:
    """Stop any running run, then delete every run row and cell row."""
    require(access, ProjectRole.EDITOR)
    report_id = report.id
    document.lock_report(db, report_id)
    _stop_running(db, report_id, status=ReportRunStatus.STOPPED)
    db.execute(delete(ReportCellRun).where(ReportCellRun.report_id == report_id))
    db.execute(delete(ReportCell).where(ReportCell.report_id == report_id))
    db.commit()
    return MessageResponse(message="Report outputs cleared")


def reap_stale_report_runs(db: Session) -> int:
    """Settle running rows whose job is gone and return the count, the caller commits.

    Past the backstop a row is `timeout`, otherwise a lapsed job lease
    makes it `error`. The jobs close either way.
    """
    backstop = timedelta(seconds=settings.report_run_job_timeout)
    backstop += REPORT_RUN_BACKSTOP_SLACK
    running = ReportCellRun.status == ReportRunStatus.RUNNING
    timed_out = db.scalars(
        select(ReportCellRun.id).where(
            running, ReportCellRun.created_at < db_now(-backstop)
        )
    ).all()
    stale = db.scalars(
        select(Job.ref_id).where(
            Job.kind == "cell_run",
            Job.done_at.is_(None),
            Job.lease_until <= db_now(),
        )
    ).all()
    reaped = 0
    for run_ids, status, reason in (
        (timed_out, ReportRunStatus.TIMEOUT, _TIMEOUT_REASON),
        (stale, ReportRunStatus.ERROR, _STALE_REASON),
    ):
        for run_id in run_ids:
            reaped += cast(
                "CursorResult[Any]",
                db.execute(
                    update(ReportCellRun)
                    .where(ReportCellRun.id == run_id, running)
                    .values(status=status, reason=reason, finished_at=db_now())
                ),
            ).rowcount
            jobs.mark_done(db, "cell_run", run_id)
    return reaped


__all__ = [
    "REPORT_RUN_BACKSTOP_SLACK",
    "BegunCellRun",
    "begin_cell_run",
    "clear_outputs",
    "load_outputs",
    "reap_stale_report_runs",
    "start_run",
    "stop_run",
]
