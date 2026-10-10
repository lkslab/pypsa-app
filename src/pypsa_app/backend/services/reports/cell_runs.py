"""Report cell runs: the fence extractor, the per-process run registry, and the
sidecar (`workdir.report_outputs_path`) a run's progress and outcome live in.

A run drives `execution.stream_cell_run` over a document-prefix of a report's
python cells, rewriting the sidecar as each cell reports in. The task itself
is DB-free: `start_run` snapshots every DB-derived value (the cells, the
project's networks, the exec config) before scheduling it, so cancelling or
superseding a run never needs a session. `ReportRunRegistry` mirrors
`services.agent.turns.TurnRegistry`'s task-per-subject shape, with an extra
`_marks` map so a cancelled run's own except clause knows which terminal state
(`stopped`/`superseded`) to write.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import hashlib
import logging
import re
from typing import TYPE_CHECKING, Any

from sqlalchemy import select, update
from sqlalchemy.orm import joinedload

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import (
    delete_report_outputs,
    project_dir,
    read_report_file,
    read_report_outputs,
    write_report_outputs,
)
from pypsa_app.backend.liveness import current_instance_id, owner_gone
from pypsa_app.backend.models import Project, Report, utcnow
from pypsa_app.backend.schemas.report import ReportCellEntry, ReportOutputs, ReportRun
from pypsa_app.backend.services import execution
from pypsa_app.backend.services.agent.turn_spec import (
    exec_payload,
    live_run_id,
    project_networks_payload,
)
from pypsa_app.backend.services.execution import ExecutionHostError
from runner.percall.cell_run import CellRunRequest, CellSpec
from runner.percall.models import ExecConfig, ExecProject, ProjectNetworkInfo

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# A run whose owning instance stopped heartbeating, settled by the reaper.
_ORPHANED_REASON = "The app instance running this report went away"

# The outer guard past the executor's own tight bound (`report_run_timeout`),
# giving the driver process room to notice its own timeout and report it
# before this task's guard would otherwise fire first.
_OUTER_TIMEOUT_SLACK = 30

# How long `_consume`'s `finally` waits, once, for a per-cell write already
# in flight when the run ends -- long enough for a normal disk write, short
# enough that a stuck disk can't hang a cancel indefinitely.
_PENDING_WRITE_TIMEOUT = 5

# `runner.percall.cell_run.Outcome`'s values; anything else in an `end` event
# maps to "error" rather than landing raw in a Literal-typed sidecar field.
_TERMINAL_OUTCOMES = frozenset({"done", "error", "timeout"})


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
    """`start_run` re-checked under the report's own lock and found the row
    gone -- a concurrent delete (a single report, or a project/user cascade)
    finished while this call was queued behind it. Refusing here is what
    keeps a queued start from resurrecting a deleted report's sidecar and
    `.pypsa-app/` dir."""

    status_code = 404

    def __init__(self) -> None:
        super().__init__("Report not found")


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


def load_outputs(project: Project, report_id: uuid.UUID) -> ReportOutputs:
    """A report's current sidecar, or the empty shape when no run ever started."""
    data = read_report_outputs(project, report_id)
    if data is None:
        return ReportOutputs(run=None, cells=[])
    return ReportOutputs.model_validate(data)


# ── the registry ─────────────────────────────────────────────────────────────
class ReportRunRegistry:
    """The live report-run tasks for one API process.

    A process-wide singleton lives on ``app.state.report_runs``, reached from
    routes through ``api/deps.get_report_run_registry``, mirroring
    ``services.agent.turns.TurnRegistry``.

    ``lock`` serialises start/stop/clear/delete per report: two concurrent
    starts (a double-click, two editors) would otherwise both observe the
    same live task, both supersede it, and both schedule a replacement --
    `schedule` just overwrites ``_tasks[report_id]``, so the loser's task
    would run on unreferenced and unstoppable. Locks are created on demand and
    never evicted: a report is run at most a handful of times per process
    life, so the dict stays small, and removing a lock while another waiter
    might still be queued on it would let a fresh caller create a second,
    unsynchronized lock for the same report.
    """

    def __init__(self) -> None:
        self._tasks: dict[uuid.UUID, asyncio.Task[None]] = {}
        self._marks: dict[uuid.UUID, str] = {}
        self._locks: dict[uuid.UUID, asyncio.Lock] = {}

    def is_active(self, report_id: uuid.UUID) -> bool:
        task = self._tasks.get(report_id)
        return task is not None and not task.done()

    def lock(self, report_id: uuid.UUID) -> asyncio.Lock:
        """The lock guarding `report_id`'s cancel-then-mutate sequence.

        Every caller that cancels a live run and then changes what the
        registry tracks (superseding it, clearing its sidecar, deleting the
        report) must hold this for the whole sequence, not just the cancel.
        """
        existing = self._locks.get(report_id)
        if existing is None:
            existing = self._locks[report_id] = asyncio.Lock()
        return existing

    def schedule(self, report_id: uuid.UUID, coro: Any) -> None:
        """Spawn `coro` as the live task for `report_id`. Caller must hold
        `self.lock(report_id)`."""
        self._tasks[report_id] = asyncio.get_running_loop().create_task(coro)

    async def cancel(self, report_id: uuid.UUID, *, mark: str) -> bool:
        """Cancel `report_id`'s live task, tagged `mark` for its own except
        clause to read back. Returns whether a live task actually existed.

        Idempotent: a no-op, returning False, when nothing is running. Caller
        must hold `self.lock(report_id)`.
        """
        task = self._tasks.get(report_id)
        if task is None or task.done():
            return False
        self._marks[report_id] = mark
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        self._tasks.pop(report_id, None)
        self._marks.pop(report_id, None)
        return True


def _apply_event(sidecar: dict[str, Any], event: dict[str, Any]) -> bool:
    """Fold one `execution.stream_cell_run` event into `sidecar` in place.

    Returns whether the sidecar actually changed and should be persisted
    right away: a "started" or "cell" event with an in-range index, never an
    "end" one (the run's `finally` writes the settled state once the stream
    closes).
    """
    kind = event.get("event")
    if kind == "started":
        index = event["index"]
        if not (0 <= index < sidecar["run"]["total"]):
            return False
        sidecar["run"]["current"] = index
        return True
    if kind == "cell":
        index = event["index"]
        total = sidecar["run"]["total"]
        if not (0 <= index < total):
            return False
        sidecar["cells"][index] = {
            "hash": event["hash"],
            "outputs": event.get("outputs", []),
        }
        sidecar["run"]["index"] = index + 1
        return True
    if kind == "end":
        outcome = event.get("outcome")
        sidecar["run"]["state"] = outcome if outcome in _TERMINAL_OUTCOMES else "error"
        sidecar["run"]["reason"] = event.get("detail")
    return False


def release_report_run_owner(report_id: uuid.UUID, owner: uuid.UUID) -> None:
    """Clear the report's run owner, only while it still names `owner`."""
    with new_session() as db:
        db.execute(
            update(Report)
            .where(Report.id == report_id, Report.run_owner_instance_id == owner)
            .values(run_owner_instance_id=None, updated_at=Report.updated_at)
            .execution_options(synchronize_session=False)
        )
        db.commit()


async def _release_owner(report_id: uuid.UUID, owner: uuid.UUID) -> None:
    """`release_report_run_owner` off-loop, a failure only logs for the reaper."""
    try:
        await asyncio.to_thread(release_report_run_owner, report_id, owner)
    except Exception:
        logger.warning(
            "Could not release a report run's owner",
            extra={"report_id": str(report_id)},
            exc_info=True,
        )


# ── the run task ─────────────────────────────────────────────────────────────
async def _consume(
    report_id: uuid.UUID,
    project: Project,
    registry: ReportRunRegistry,
    request: CellRunRequest,
    sidecar: dict[str, Any],
    outer_timeout: float,
    owner: uuid.UUID,
) -> None:
    """Drive one run to completion, rewriting the sidecar as it goes.

    DB-free apart from releasing the report's run owner in `finally`:
    `request`/`sidecar` already carry everything `start_run` derived
    from the database. Cancelling this task (`registry.cancel`) closes
    `execution.stream_cell_run`'s stream at whatever await it is suspended on, which
    tears down the child process or microVM through the transport's own path.

    The per-cell write below is the bulk one (a full `json.dump` of every
    cell's outputs, per event) and runs off-loop through `asyncio.to_thread`,
    tracked via `write_fut` so a cancellation landing mid-write doesn't lose
    it: `_write_async` awaits the future shielded, so cancelling the *await*
    (what `asyncio.CancelledError`/`TimeoutError` do here) leaves the thread
    itself running rather than orphaning it. It dumps a `copy.deepcopy` of
    `sidecar` rather than the live dict, since the except/finally paths below
    mutate `sidecar` right after such a cancellation, and a bare reference
    would let the thread's `json.dump` either read a half-mutated dict or hit
    `RuntimeError: dictionary changed size during iteration`. `finally` still
    waits, once, for that in-flight write before its own settle write, so the
    settle write is provably the last one to land on disk.
    """
    write_fut: asyncio.Future[None] | None = None

    def _write() -> None:
        write_report_outputs(project, report_id, sidecar)

    async def _write_async() -> None:
        nonlocal write_fut
        write_fut = asyncio.ensure_future(
            asyncio.to_thread(
                write_report_outputs, project, report_id, copy.deepcopy(sidecar)
            )
        )
        await asyncio.shield(write_fut)

    try:
        async with asyncio.timeout(outer_timeout):
            async for event in execution.stream_cell_run(request):
                if _apply_event(sidecar, event):
                    await _write_async()
        # The stream closed without an `end` event (a clean but silent end):
        # leaving "running" forever would 500 every later `GET /outputs`.
        if sidecar["run"]["state"] == "running":
            sidecar["run"]["state"] = "error"
            sidecar["run"]["reason"] = "The run ended without reporting an outcome"
    except TimeoutError:
        sidecar["run"]["state"] = "timeout"
        sidecar["run"]["reason"] = "The run exceeded its time limit"
    except asyncio.CancelledError:
        sidecar["run"]["state"] = registry._marks.get(report_id, "stopped")  # noqa: SLF001 same-module registry internals
        raise
    except ExecutionHostError as e:
        sidecar["run"]["state"] = "error"
        sidecar["run"]["reason"] = e.detail
    except Exception:
        logger.exception("Report run failed", extra={"report_id": str(report_id)})
        sidecar["run"]["state"] = "error"
        sidecar["run"]["reason"] = "The run failed unexpectedly"
    finally:
        # A write thread cancelled out from under `_write_async`'s shielded
        # await is still running here: wait for it, bounded, so its stale
        # snapshot can't land on disk after the settle write below and
        # resurrect "running". `wait_for`'s own timeout is shielded off the
        # future too -- a slow disk just leaves the thread running detached,
        # it never re-cancels it.
        if write_fut is not None and not write_fut.done():
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    asyncio.shield(write_fut), timeout=_PENDING_WRITE_TIMEOUT
                )
        sidecar["run"]["finished"] = utcnow().isoformat()
        try:
            _write()
        except OSError:
            logger.warning(
                "Could not write a report run's final sidecar",
                extra={"report_id": str(report_id)},
                exc_info=True,
            )
        finally:
            # Before the registry pop: a superseding `start_run` awaits this
            # task, so its own owner stamp must land after this release.
            await _release_owner(report_id, owner)
            # Only pop an entry that is still ours: a task cancelled by
            # something other than `registry.cancel` (should not happen, but
            # cheap to guard) must never remove a run that has since
            # superseded it.
            if registry._tasks.get(report_id) is asyncio.current_task():  # noqa: SLF001 same-module registry internals
                registry._tasks.pop(report_id, None)  # noqa: SLF001 same-module registry internals
            registry._marks.pop(report_id, None)  # noqa: SLF001 same-module registry internals


# ── entry points ─────────────────────────────────────────────────────────────
async def start_run(
    db: Session,
    report: Report,
    project: Project,
    registry: ReportRunRegistry,
    upto: int | None,
    *,
    user_id: str,
) -> ReportRun:
    """Start a fresh run over `report`'s document, up to and including cell
    `upto` (every cell when `upto` is None).

    Supersedes any run already live on this report. Every DB-derived value
    the background task needs is resolved here, before it is scheduled, so
    the task itself never touches the database.
    """
    payload_exec = exec_payload()
    if payload_exec is None:
        raise ReportExecDisabledError

    # The whole sequence -- existence recheck, cancel, cell extraction,
    # carry-over, sidecar write, schedule -- is one atomic unit under the
    # report's own lock. Without it, two concurrent starts could both
    # supersede the same live task and then both schedule a replacement, the
    # second silently orphaning the first. And without the recheck, a start
    # queued behind a report/project delete that already holds this lock
    # would wake up once the delete releases it and schedule a run for a
    # report whose row and files are already gone, recreating the sidecar
    # (and, for a provisioned project, `.pypsa-app/` itself) behind the
    # delete's back -- see `services.projects.project.delete_project_cascade`
    # and `services.reports.report.delete_report`, which hold this same lock for
    # their whole delete for exactly this reason.
    async with registry.lock(report.id):
        # `populate_existing=True` forces a real SELECT: a plain `db.get`
        # would return this session's identity-mapped instance -- still
        # present -- without ever re-querying, so a delete committed by
        # another session's cascade would go unnoticed here.
        if db.get(Report, report.id, populate_existing=True) is None:
            raise ReportGoneError

        await registry.cancel(report.id, mark="superseded")

        cells = extract_cells(read_report_file(project, report.id))
        if not cells:
            raise ReportNoCellsError
        if upto is not None and not (0 <= upto < len(cells)):
            raise ReportRunRangeError(upto, len(cells))

        total = (upto + 1) if upto is not None else len(cells)

        previous = read_report_outputs(project, report.id)
        cell_entries = _carry_over(previous, cells)

        run = ReportRun(
            state="running",
            started=utcnow(),
            finished=None,
            total=total,
            index=0,
            reason=None,
        )
        request = CellRunRequest(
            user_id=user_id,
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
        sidecar: dict[str, Any] = {
            "run": run.model_dump(mode="json"),
            "cells": [
                ReportCellEntry.model_validate(e).model_dump() for e in cell_entries
            ],
        }
        owner = current_instance_id()
        # Stamp (and commit) the owner before the sidecar write, so a `running`
        # sidecar is never left behind a NULL owner no reaper selects. Accepted
        # edge: if the sidecar write fails right after this commit, a previous
        # stale owner's `running` sidecar sits behind this live owner until this
        # instance goes stale; the next successful run self-heals it.
        db.execute(
            update(Report)
            .where(Report.id == report.id)
            .values(
                run_owner_instance_id=owner,
                # Pinned: `updated_at` is the editor's save token, not run state.
                updated_at=Report.updated_at,
            )
            .execution_options(synchronize_session=False)
        )
        db.commit()
        write_report_outputs(project, report.id, sidecar)

        outer_timeout = payload_exec["report_run_timeout"] + _OUTER_TIMEOUT_SLACK
        registry.schedule(
            report.id,
            _consume(
                report.id, project, registry, request, sidecar, outer_timeout, owner
            ),
        )
    return run


async def stop_run(
    report: Report, project: Project, registry: ReportRunRegistry
) -> ReportOutputs:
    """Cancel `report`'s live run, if any. A no-op (200, current sidecar)
    when nothing is running."""
    async with registry.lock(report.id):
        await registry.cancel(report.id, mark="stopped")
    return load_outputs(project, report.id)


async def clear_outputs(
    report: Report, project: Project, registry: ReportRunRegistry
) -> None:
    """Cancel any live run, then delete the sidecar."""
    async with registry.lock(report.id):
        await registry.cancel(report.id, mark="stopped")
        delete_report_outputs(project, report.id)


def reap_stale_report_runs(db: Session) -> int:
    """Settle the runs of reports whose owning instance is gone.

    A sidecar still `running` becomes `error`, then the owner column is cleared
    guarded on the stale id. An unwritable sidecar logs and keeps the column for
    the next pass. Sidecar writes carry no fence, so a blipped owner's later write
    may land. Caller commits. Returns the count reaped.
    """
    reports = (
        db.scalars(
            select(Report)
            .options(joinedload(Report.project))
            .where(
                Report.run_owner_instance_id.is_not(None),
                owner_gone(Report.run_owner_instance_id),
            )
        )
        .unique()
        .all()
    )
    reaped = 0
    for report in reports:
        stale = report.run_owner_instance_id
        # Lock the row and re-check the owner before touching the sidecar, so a
        # live instance's start_run cannot have its fresh sidecar overwritten.
        locked = db.scalar(
            select(Report.id)
            .where(Report.id == report.id, Report.run_owner_instance_id == stale)
            .with_for_update()
        )
        if locked is None:
            continue
        try:
            data = read_report_outputs(report.project, report.id)
            run = data.get("run") if data is not None else None
            if (
                data is not None
                and isinstance(run, dict)
                and run.get("state") == "running"
            ):
                run["state"] = "error"
                run["reason"] = _ORPHANED_REASON
                run["finished"] = utcnow().isoformat()
                write_report_outputs(report.project, report.id, data)
        except OSError:
            logger.warning(
                "Could not settle a stale report run's sidecar",
                extra={"report_id": str(report.id)},
                exc_info=True,
            )
            continue
        db.execute(
            update(Report)
            .where(Report.id == report.id, Report.run_owner_instance_id == stale)
            .values(run_owner_instance_id=None, updated_at=Report.updated_at)
            .execution_options(synchronize_session=False)
        )
        reaped += 1
    return reaped


__all__ = [
    "ReportExecDisabledError",
    "ReportGoneError",
    "ReportNoCellsError",
    "ReportRunRangeError",
    "ReportRunRegistry",
    "clear_outputs",
    "extract_cells",
    "load_outputs",
    "reap_stale_report_runs",
    "start_run",
    "stop_run",
]
