"""Report cell runs: the fence extractor, the run rows, and the sidecar.

A run's lifecycle lives on its `report_runs` row (`models.ReportCellRun`): status,
reason, progress and the heartbeat the agent's pushes keep fresh. The cell
outputs live in the report's sidecar (`workdir.report_outputs_path`), whose only
key is `cells`. `start_run` inserts the row and hands the agent a detached job
(`execution.start_cell_run`); the agent pushes cell events to
`services.reports.run_push`, which folds them into row and sidecar. Stop, clear,
delete and supersede settle the row in the request itself, which the agent reads
as a cancel off its next push ack. `reap_stale_report_runs` errors a run whose
heartbeat went stale or that outlived its backstop. No lifecycle step writes a
file, and the api keeps no per-process state about a run.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from agent_contract.schemas import CellRunJob
from pypsa_app.backend.auth.credentials import mint_scoped_credential
from pypsa_app.backend.claims import db_now
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import (
    delete_report_outputs,
    project_dir,
    read_report_file,
    read_report_outputs,
    write_report_outputs,
)
from pypsa_app.backend.models import Project, Report, ReportCellRun, ReportRunStatus
from pypsa_app.backend.schemas.report import ReportCellEntry, ReportOutputs, ReportRun
from pypsa_app.backend.services import execution
from pypsa_app.backend.services.agent.turn_spec import (
    exec_payload,
    live_run_id,
    project_networks_payload,
    resolve_app_url,
)
from pypsa_app.backend.services.execution import ExecutionHostError
from pypsa_app.backend.settings import settings
from runner.percall.cell_run import CellRunRequest, CellSpec
from runner.percall.models import ExecConfig, ExecProject, ProjectNetworkInfo

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# A running row whose heartbeat is older than this lost its agent job. The agent
# keeps the heartbeat fresh with a push every 5 s.
REPORT_RUN_STALE_AFTER = timedelta(seconds=30)
# Added to `report_run_job_timeout`: past it a run is timed out whatever its
# heartbeat says, so a job that keeps pushing but never ends cannot run forever.
REPORT_RUN_BACKSTOP_SLACK = timedelta(seconds=120)

_TIMEOUT_REASON = "The run exceeded its time limit"
_STALE_REASON = "The execution host stopped reporting this run"


class ReportExecDisabledError(DomainError):
    """Report cell execution is off instance-wide (`agent_exec_active`)."""

    status_code = 503

    def __init__(self) -> None:
        super().__init__("Report cell execution is disabled on this deployment")


class ReportNoCellsError(DomainError):
    """A report carries no `{python}` fenced cell to run."""

    status_code = 422

    def __init__(self) -> None:
        super().__init__("This report has no python cells to run")


class ReportRunRangeError(DomainError):
    """`upto` names a cell index outside the document."""

    status_code = 422

    def __init__(self, upto: int, total: int) -> None:
        super().__init__(f"upto={upto} is out of range for {total} cell(s)")


class ReportGoneError(DomainError):
    """`start_run` locked the report's row and found it gone -- a concurrent
    delete (a single report, or a project/user cascade) finished first.
    Refusing here is what keeps a start from resurrecting a deleted report's
    sidecar and `.pypsa-app/` dir."""

    status_code = 404

    def __init__(self) -> None:
        super().__init__("Report not found")


class ReportRunConflictError(DomainError):
    """The one-running-row index refused the insert: another start won."""

    status_code = 409

    def __init__(self) -> None:
        super().__init__("Another run just started on this report")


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
    shared with the per-call driver (`runner.percall.cell_run`/`cell_driver`)."""
    return hashlib.sha256(code.removesuffix("\n").encode()).hexdigest()


def extract_cells(markdown: str) -> list[dict[str, Any]]:
    """Every `{python}` fenced cell in `markdown`, in document order, as
    `{"index", "hash", "code"}` dicts (`runner.percall.cell_run.CellSpec`'s shape).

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
    )


def load_outputs(db: Session, report: Report) -> ReportOutputs:
    """The newest run's row plus the sidecar's cells. `run` is None when no run
    row exists (never run, or cleared)."""
    row = db.scalars(
        select(ReportCellRun)
        .where(ReportCellRun.report_id == report.id)
        .order_by(ReportCellRun.created_at.desc())
        .limit(1)
    ).first()
    data = read_report_outputs(report.project, report.id)
    cells = [ReportCellEntry.model_validate(c) for c in (data or {}).get("cells") or []]
    return ReportOutputs(run=_run_of(row) if row is not None else None, cells=cells)


def _guarded_stop(db: Session, report_id: uuid.UUID) -> None:
    db.execute(
        update(ReportCellRun)
        .where(
            ReportCellRun.report_id == report_id,
            ReportCellRun.status == ReportRunStatus.RUNNING,
        )
        .values(status=ReportRunStatus.STOPPED, finished_at=db_now())
    )


# ── entry points ─────────────────────────────────────────────────────────────
def _begin_run(
    report_id: uuid.UUID,
    run_id: uuid.UUID,
    upto: int | None,
    user_id: uuid.UUID,
    payload_exec: dict[str, Any],
) -> tuple[CellRunRequest, ReportRun]:
    """The start transaction: fence the report, supersede, insert, seed the sidecar.

    The guarded write on the report row is the fence: it takes the row lock
    (Postgres) or the write lock (SQLite) before any read, so starts on one
    report serialise and the last one wins.
    """
    with new_session() as db:
        locked = cast(
            "CursorResult[Any]",
            db.execute(
                update(Report)
                .where(Report.id == report_id)
                # Pinned: `updated_at` is the editor's save token, not run state.
                .values(updated_at=Report.updated_at)
            ),
        ).rowcount
        report = db.get(Report, report_id) if locked else None
        if report is None:
            db.rollback()
            raise ReportGoneError
        project = report.project

        cells = extract_cells(read_report_file(project, report_id))
        if not cells:
            raise ReportNoCellsError
        if upto is not None and not (0 <= upto < len(cells)):
            raise ReportRunRangeError(upto, len(cells))
        total = (upto + 1) if upto is not None else len(cells)

        db.execute(
            delete(ReportCellRun).where(
                ReportCellRun.report_id == report_id,
                ReportCellRun.status != ReportRunStatus.RUNNING,
            )
        )
        db.execute(
            update(ReportCellRun)
            .where(
                ReportCellRun.report_id == report_id,
                ReportCellRun.status == ReportRunStatus.RUNNING,
            )
            .values(status=ReportRunStatus.SUPERSEDED, finished_at=db_now())
        )
        row = ReportCellRun(
            id=run_id,
            report_id=report_id,
            status=ReportRunStatus.RUNNING,
            total=total,
            heartbeat_at=db_now(),
        )
        db.add(row)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            raise ReportRunConflictError from None
        db.refresh(row)

        # The full document's length: the push route drops writes past it.
        entries = _carry_over(read_report_outputs(project, report_id), cells)
        write_report_outputs(
            project,
            report_id,
            {
                "cells": [
                    ReportCellEntry.model_validate(e).model_dump() for e in entries
                ]
            },
        )
        request = CellRunRequest(
            user_id=str(user_id),
            cells=[CellSpec.model_validate(c) for c in cells[:total]],
            exec=ExecConfig.model_validate(payload_exec),
            project=ExecProject(
                project_id=str(project.id),
                workdir=str(project_dir(project)),
                networks=[
                    ProjectNetworkInfo.model_validate(n)
                    for n in project_networks_payload(db, project.id)
                ],
                live_run_id=live_run_id(db, project.id),
            ),
        )
        run = _run_of(row)
        db.commit()
    return request, run


def _settle_handover_failure(run_id: uuid.UUID, detail: str) -> ReportRun | None:
    """Error the row if it is still running, and return it as it now stands."""
    with new_session() as db:
        db.execute(
            update(ReportCellRun)
            .where(
                ReportCellRun.id == run_id,
                ReportCellRun.status == ReportRunStatus.RUNNING,
            )
            .values(
                status=ReportRunStatus.ERROR, reason=detail[:500], finished_at=db_now()
            )
        )
        db.commit()
        row = db.get(ReportCellRun, run_id)
        return _run_of(row) if row is not None else None


async def start_run(
    report_id: uuid.UUID,
    project: Project,
    upto: int | None,
    *,
    user_id: uuid.UUID,
) -> ReportRun:
    """Start a fresh run over `report_id`'s document, up to and including cell
    `upto` (every cell when `upto` is None), superseding any running one.

    The row is the run: it commits before the agent hears of it, and the agent's
    pushes carry the run on from there. An agent that cannot take the job leaves
    the row `error` with its detail, and this still returns the run (202).
    """
    payload_exec = exec_payload()
    if payload_exec is None:
        raise ReportExecDisabledError
    run_id = uuid.uuid4()
    push_url = f"{resolve_app_url()}/api/v1/reports/{report_id}/runs/{run_id}/push"
    token = mint_scoped_credential(user_id, project.id, run_id, kind="report_run")

    request, run = await asyncio.to_thread(
        _begin_run, report_id, run_id, upto, user_id, payload_exec
    )
    job = CellRunJob(
        run_id=str(run_id),
        report_id=str(report_id),
        push_url=push_url,
        token=token,
        timeout=settings.report_run_job_timeout,
        run=request,
    )
    try:
        await asyncio.shield(execution.start_cell_run(job))
    except ExecutionHostError as e:
        settled = await asyncio.to_thread(_settle_handover_failure, run_id, e.detail)
        return settled or run
    return run


def stop_run(db: Session, report: Report) -> ReportOutputs:
    """Stop `report`'s running run, if any. A no-op (200, current outputs) when
    nothing is running. The agent learns off its next push ack."""
    _guarded_stop(db, report.id)
    db.commit()
    return load_outputs(db, report)


def clear_outputs(db: Session, report: Report) -> None:
    """Stop any running run, delete every run row, then delete the sidecar."""
    project = report.project
    report_id = report.id
    _guarded_stop(db, report_id)
    db.execute(delete(ReportCellRun).where(ReportCellRun.report_id == report_id))
    db.commit()
    delete_report_outputs(project, report_id)


def reap_stale_report_runs(db: Session) -> int:
    """Settle running rows whose job is gone. Caller commits; returns the count.

    Past the backstop a row is `timeout`; otherwise a stale heartbeat makes it
    `error`. Both are guarded on `running` and measured on the database clock.
    No file is touched: the sidecar holds no lifecycle state.
    """
    backstop = timedelta(seconds=settings.report_run_job_timeout)
    backstop += REPORT_RUN_BACKSTOP_SLACK
    running = ReportCellRun.status == ReportRunStatus.RUNNING
    timed_out = cast(
        "CursorResult[Any]",
        db.execute(
            update(ReportCellRun)
            .where(running, ReportCellRun.created_at < db_now(-backstop))
            .values(
                status=ReportRunStatus.TIMEOUT,
                reason=_TIMEOUT_REASON,
                finished_at=db_now(),
            )
        ),
    ).rowcount
    stale = cast(
        "CursorResult[Any]",
        db.execute(
            update(ReportCellRun)
            .where(
                running, ReportCellRun.heartbeat_at < db_now(-REPORT_RUN_STALE_AFTER)
            )
            .values(
                status=ReportRunStatus.ERROR,
                reason=_STALE_REASON,
                finished_at=db_now(),
            )
        ),
    ).rowcount
    return timed_out + stale


__all__ = [
    "REPORT_RUN_BACKSTOP_SLACK",
    "REPORT_RUN_STALE_AFTER",
    "ReportExecDisabledError",
    "ReportGoneError",
    "ReportNoCellsError",
    "ReportRunConflictError",
    "ReportRunRangeError",
    "clear_outputs",
    "extract_cells",
    "load_outputs",
    "reap_stale_report_runs",
    "start_run",
    "stop_run",
]
