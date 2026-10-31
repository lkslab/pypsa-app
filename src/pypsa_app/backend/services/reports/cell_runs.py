"""Report cell runs: the fence extractor, the run rows, and the sidecar."""

from __future__ import annotations

import hashlib
import logging
import re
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
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    Job,
    Project,
    ProjectRole,
    Report,
    ReportCellRun,
    ReportRunStatus,
)
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.exec import ExecConfig, ExecProject, ProjectNetworkInfo
from pypsa_app.backend.schemas.report import ReportCellEntry, ReportOutputs, ReportRun
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.execution.view import exec_payload
from pypsa_app.backend.services.networks.scan import ready_networks
from pypsa_app.backend.services.reports.cell_run import CellRunRequest, CellSpec
from pypsa_app.backend.services.reports.run_sink import REASON_MAX
from pypsa_app.backend.services.runs.live import live_run
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import (
    delete_report_outputs,
    project_dir,
    read_report_file,
    read_report_outputs,
    write_report_outputs,
)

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


# ── fence extraction ─────────────────────────────────────────────────────────
# The opener accepts column 0 only. A run always
# flushes the editor's own markdown serialization first, so both sides read
# the same normalized bytes; the editor (`@tiptap/markdown`) only ever
# serializes a `{python}` fence at column 0 when it's a top-level (direct
# child of `doc`) code block, and at 2+ spaces when it's nested in a list
# (the default `indentSize`). Column-0-only openers therefore make this
# file's cell set identical to the editor's own top-level-only rule
# (`collectCellCodes`, the node-view factory's depth guard) for anything the
# editor itself wrote. The one edge this doesn't cover: a fence hand-written
# with 1-3 leading spaces at the top level, never round-tripped through the
# editor, still renders as a cell in the doc but isn't runnable until saved
# from the editor once -- accepted rather than worth tracking indent context
# for. The closer stays tolerant of 0-3 leading spaces (editor-serialized
# closers are at column 0 anyway): a backtick fence's info string cannot
# itself contain a backtick (the trailing lookahead), a tilde fence has no
# such restriction, and a closer is any run of the opener's own character, at
# least as long as the opener; one never closed runs to the end of the
# document.
_FENCE_RE = re.compile(r"^(`{3,}(?=[^`]*$)|~{3,})")
_PYTHON_CELL_RE = re.compile(r"^\{python\}")


def _cell_hash(code: str) -> str:
    """SHA-256 hex of `code` with one trailing newline stripped, the hash rule
    shared with the cell driver (`cell_run`/`cell_driver`)."""
    return hashlib.sha256(code.removesuffix("\n").encode()).hexdigest()


def extract_cells(markdown: str) -> list[dict[str, Any]]:
    """Every `{python}` fenced cell in `markdown`, in document order, as
    `{"index", "hash", "code"}` dicts (`cell_run.CellSpec`'s shape).

    A fence whose info string does not start with `{python}` (a plain
    `python` fence, a bash fence, an info-string tail after it, ...) is not a
    cell -- its body is skipped, not extracted. Nor is a fence whose opener
    isn't flush at column 0 (see `_FENCE_RE`'s comment) -- a list-nested
    fence, for instance. `code` is the fenced body's lines joined with
    `\\n`, with no trailing newline appended.
    """
    cells: list[dict[str, Any]] = []
    fence: str | None = None
    body: list[str] | None = None
    index = 0

    def _close() -> None:
        nonlocal index
        if body is not None:
            code = "\n".join(body)
            cells.append({"index": index, "hash": _cell_hash(code), "code": code})
            index += 1

    for line in markdown.split("\n"):
        if fence is None:
            opener = _FENCE_RE.match(line)
            if not opener:
                continue
            fence = opener.group(1)
            info = line[opener.end() :].strip()
            body = [] if _PYTHON_CELL_RE.match(info) else None
            continue
        closer = re.fullmatch(
            rf" {{0,3}}{re.escape(fence[0])}{{{len(fence)},}}\s*", line
        )
        if closer:
            _close()
            fence = None
            body = None
            continue
        if body is not None:
            body.append(line)

    if fence is not None:  # an unclosed fence runs to the end of the document
        _close()
    return cells


# ── stale-carry-over ─────────────────────────────────────────────────────────
def _carry_over(
    previous: dict[str, Any] | None, cells: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The sidecar's fresh `cells` list, positionally rebuilt over `cells`.

    Two-pass: a hash match (nth match among equals, each previous entry
    consumed once) wins first; a cell left unmatched then falls back to the
    previous entry at its own document position, if that slot was not already
    claimed by someone else's hash match -- shown stale, keeping its old hash.
    Anything still unmatched starts fresh, with no outputs yet.
    """
    prev_cells: list[dict[str, Any]] = list((previous or {}).get("cells") or [])
    matched: list[dict[str, Any] | None] = [None] * len(cells)
    consumed = [False] * len(prev_cells)

    by_hash: dict[str, list[int]] = {}
    for i, entry in enumerate(prev_cells):
        by_hash.setdefault(entry["hash"], []).append(i)
    cursor: dict[str, int] = {}

    for position, cell in enumerate(cells):
        indices = by_hash.get(cell["hash"])
        if not indices:
            continue
        seen = cursor.get(cell["hash"], 0)
        if seen >= len(indices):
            continue
        cursor[cell["hash"]] = seen + 1
        idx = indices[seen]
        consumed[idx] = True
        matched[position] = {
            "hash": cell["hash"],
            "outputs": prev_cells[idx]["outputs"],
        }

    for position, cell in enumerate(cells):
        if matched[position] is not None:
            continue
        if position < len(prev_cells) and not consumed[position]:
            consumed[position] = True
            matched[position] = dict(prev_cells[position])
        else:
            matched[position] = {"hash": cell["hash"], "outputs": []}

    return [entry for entry in matched if entry is not None]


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
    """The newest run's row plus the sidecar's cells, `run` None when no row exists."""
    row = db.scalars(
        select(ReportCellRun)
        .where(ReportCellRun.report_id == report.id)
        .order_by(
            (ReportCellRun.status == ReportRunStatus.RUNNING).desc(),
            ReportCellRun.created_at.desc(),
        )
        .limit(1)
    ).first()
    data = read_report_outputs(report.project, report.id)
    cells = [ReportCellEntry.model_validate(c) for c in (data or {}).get("cells") or []]
    return ReportOutputs(run=_run_of(row) if row is not None else None, cells=cells)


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


def fence_report(db: Session, report_id: uuid.UUID) -> bool:
    """Take the report row's write lock, False when the report is gone.

    Every writer of a report's run rows takes this first, so their lock order
    (report, then run rows) is one and the same. `updated_at` is pinned: it is
    the editor's save token, not run state.
    """
    return bool(
        cast(
            "CursorResult[Any]",
            db.execute(
                update(Report)
                .where(Report.id == report_id)
                .values(updated_at=Report.updated_at)
            ),
        ).rowcount
    )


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
            if report is not None and row.cells:
                return BegunCellRun(
                    report.id,
                    _cell_request(db, report.project, row.cells, payload_exec),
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
    if not fence_report(db, report_id):
        db.rollback()
        msg = "Report not found"
        raise NotFoundError(msg)
    project = report.project

    cells = extract_cells(read_report_file(project, report_id))
    if not cells:
        msg = "This report has no python cells to run"
        raise UnprocessableError(msg)
    if upto is not None and not (0 <= upto < len(cells)):
        msg = f"upto={upto} is out of range for {len(cells)} cell(s)"
        raise UnprocessableError(msg)
    total = (upto + 1) if upto is not None else len(cells)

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
        cells=cells[:total],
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

    entries = _carry_over(read_report_outputs(project, report_id), cells)
    write_report_outputs(
        project,
        report_id,
        {"cells": [ReportCellEntry.model_validate(e).model_dump() for e in entries]},
    )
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
    """Stop any running run, delete every run row, then delete the sidecar."""
    require(access, ProjectRole.EDITOR)
    project = report.project
    report_id = report.id
    fence_report(db, report_id)
    _stop_running(db, report_id, status=ReportRunStatus.STOPPED)
    db.execute(delete(ReportCellRun).where(ReportCellRun.report_id == report_id))
    db.commit()
    delete_report_outputs(project, report_id)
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
    "extract_cells",
    "fence_report",
    "load_outputs",
    "reap_stale_report_runs",
    "start_run",
    "stop_run",
]
