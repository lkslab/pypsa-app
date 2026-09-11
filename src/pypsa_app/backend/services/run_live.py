"""Live surfaces for a local (Prefect-executed) run: logs, cancel, workflow tab.

A local run's ``Run.id`` is the id of the Prefect flow run executing it
(``services/run_dispatch.py``), and its progress lives in two places the app
DB does not: Prefect holds the log lines, and the run's app-private snkmt
database holds job/rule counts and the DAG. Nothing here ever writes a log
line into the app DB; these functions read the two live sources on demand,
the same way ``services/run_remote.py`` reads an HPC run's Snakedispatch
client. ``sse_frame`` is exported for that module to reuse, since an HPC
run's console lines need the same SSE framing as a local run's Prefect log
lines.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
import time
from typing import TYPE_CHECKING, Any

from prefect import get_client
from prefect.client.schemas.filters import LogFilter, LogFilterFlowRunId
from prefect.client.schemas.sorting import LogSort
from prefect.exceptions import ObjectNotFound
from prefect.states import Cancelling

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import Project, Run, RunStatus
from pypsa_app.backend.services import local_workflow_db
from pypsa_app.backend.services.project_workdir import (
    snkmt_db_path as _project_snkmt_db_path,
)
from pypsa_app.backend.services.run_status import TERMINAL_STATUSES

if TYPE_CHECKING:
    import uuid
    from collections.abc import AsyncIterator
    from pathlib import Path

    from prefect.client.orchestration import PrefectClient
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# How often the log pollers re-check Prefect while a flow run is still going,
# and while draining once it has settled.
_LOG_POLL_INTERVAL = 0.5
# The server caps a single read_logs page (its own default limit); paginate
# past it explicitly rather than trusting a single unbounded read.
_LOG_PAGE_SIZE = 200
# Once terminal, the drain phase waits at least this long (roughly the API
# log handler's own batch interval) before it will accept a quiet poll as
# proof there is nothing left; it keeps going past that as long as polls
# keep turning up new lines.
_DRAIN_MIN_WAIT = 2.0
# Absolute ceiling on the drain phase, regardless of activity, so a backend
# that never goes quiet can't hang a caller forever.
_DRAIN_TIMEOUT = 10.0
# How often to poll a run's row while awaiting its Snakedispatch job id. Short
# is fine, this window is just the wrapper flow's own submit round trip, not
# the remote job's runtime.
HPC_SUBMIT_POLL_INTERVAL = 1.0


_NO_WORKFLOW_DATA_MSG = "Workflow data not available for this run"


class NoWorkflowDataError(DomainError):
    """No snkmt workflow data exists yet for this run's project."""

    status_code = 404


def snkmt_db_path(project: Project) -> Path:
    """The snkmt database this project's latest local run logs into."""
    return _project_snkmt_db_path(project)


def refresh_local_run(run: Run, db: Session) -> None:
    """Pull job counts for a live local run from its snkmt database.

    A local run's row is only ever pushed to by the flow itself, at start and
    at completion (``tasks/run_flows.py``); the counts a caller sees while it
    is still running come from reading the database the flow is writing into,
    same as ``_read_counts`` there. Silently a no-op before the database
    exists or while it is unreadable — a run with no counts yet is still a
    perfectly good QUEUED or RUNNING row.

    A run that has not started yet has nothing to read: the project's snkmt
    database still belongs to whatever ran there last, and the flow does not
    reset it until it marks the row RUNNING (``_mark_running``, then
    ``_reset_snkmt_db``). Reading it any earlier would paint a QUEUED row
    with its predecessor's counts.
    """
    if run.project is None:
        return
    if run.status is not RunStatus.RUNNING and run.started_at is None:
        return
    db_path = snkmt_db_path(run.project)
    if not db_path.is_file():
        return
    try:
        counts = local_workflow_db.fetch_workflow_counts(db_path)
    except (sqlite3.Error, OSError):
        logger.warning("Could not read snkmt counts for run %s", run.id, exc_info=True)
        return
    if counts is None:
        return
    total, finished = counts
    if (run.total_job_count, run.jobs_finished) != (total, finished):
        run.total_job_count, run.jobs_finished = total, finished
        db.commit()


async def _read_new_logs(
    client: PrefectClient, log_filter: LogFilter, offset: int
) -> list[str]:
    """Every log message from ``offset`` onward, paginating past the server's
    per-request page cap rather than trusting one unbounded read.

    ``read_logs`` without an explicit limit is capped at the server's own
    default (its ``LimitBody`` dependency), so a flow run with more lines
    than that would otherwise go silently missing past the cap on every
    poll, not just the first.
    """
    messages: list[str] = []
    while True:
        page = await client.read_logs(
            log_filter=log_filter,
            sort=LogSort.TIMESTAMP_ASC,
            offset=offset + len(messages),
            limit=_LOG_PAGE_SIZE,
        )
        messages.extend(log.message for log in page)
        if len(page) < _LOG_PAGE_SIZE:
            return messages


def _row_terminal(run_id: uuid.UUID) -> bool:
    """True when the app Run row itself has already settled terminal.

    Independent of the flow run's own Prefect state: a worker that got
    SIGKILLed leaves its flow run RUNNING in Prefect forever, but the
    reconcile poller still marks the row terminal off its stale heartbeat.
    Without this, a caller reading that run's logs — including
    ``agent_resume``'s log tail, which blocks a resume thread on exactly this
    call — would poll a Prefect state that is never coming and hang forever.
    """
    with new_session() as db:
        run = db.get(Run, run_id)
        return run is None or run.status in TERMINAL_STATUSES


async def _collect_logs(flow_run_id: uuid.UUID) -> AsyncIterator[str]:
    """Poll Prefect for this flow run's log lines as they land.

    Runs to completion exactly once: stops after the flow run reaches a
    terminal state (or the app row does — see ``_row_terminal``) and a drain
    phase turns up nothing further, which is what lets both the SSE stream
    and the one-shot text read share this loop.

    A local run's flow executes on a daemon thread in this same process
    (``tasks/serving.py``), sharing its Prefect API log handler. That handler
    batches lines before sending them, so a line written right as the flow
    settles can still be unsent by the time the flow run's state reads
    terminal. The drain phase waits out roughly one batch interval before it
    will accept a quiet poll as proof there is nothing left, and keeps going
    past that as long as polls keep turning up more — bounded by an absolute
    ceiling so a backend that never quiets down can't hang a caller forever.
    """
    log_filter = LogFilter(flow_run_id=LogFilterFlowRunId(any_=[flow_run_id]))
    async with get_client() as client:
        sent = 0
        while True:
            new = await _read_new_logs(client, log_filter, sent)
            for message in new:
                yield message
            sent += len(new)

            try:
                flow_run = await client.read_flow_run(flow_run_id)
            except ObjectNotFound:
                return
            flow_final = flow_run.state is not None and flow_run.state.is_final()
            # The flow run id and the app row's id are the same value for
            # every run (``tasks/run_flows.py``'s whole premise), so this
            # reads the row this call is already about.
            if flow_final or await asyncio.to_thread(_row_terminal, flow_run_id):
                break
            await asyncio.sleep(_LOG_POLL_INTERVAL)

        drain_start = time.monotonic()
        while True:
            await asyncio.sleep(_LOG_POLL_INTERVAL)
            new = await _read_new_logs(client, log_filter, sent)
            for message in new:
                yield message
            sent += len(new)

            elapsed = time.monotonic() - drain_start
            if elapsed >= _DRAIN_TIMEOUT:
                return
            if not new and elapsed >= _DRAIN_MIN_WAIT:
                return


def sse_frame(message: str) -> bytes:
    """Frame one log message as a single SSE event.

    Shared with ``services/run_remote.py``'s HPC console stream, both a local
    run's Prefect log lines and an HPC run's Snakedispatch console lines need
    the same framing. A message with embedded newlines (a traceback) needs
    one ``data:`` line per physical line, mirroring sse-starlette's own
    framing, since a bare line that happened to start with ``event:`` would
    otherwise read as SSE control syntax instead of log content, and
    everything past the first embedded blank line would silently vanish
    rather than continuing the same event.
    """
    body = "".join(f"data: {part}\n" for part in message.split("\n"))
    return (body + "\n").encode()


async def prefect_log_sse(flow_run_id: uuid.UUID) -> AsyncIterator[bytes]:
    """SSE-framed log stream for a local run's flow run.

    Framed the same way the demo fixture and Snakedispatch's own stream are:
    one SSE event per log line, a trailing ``event: done`` once the flow run
    has settled and every line up to that point has been sent.
    """
    async for message in _collect_logs(flow_run_id):
        yield sse_frame(message)
    yield b"event: done\ndata: \n\n"


async def prefect_log_text_stream(flow_run_id: uuid.UUID) -> AsyncIterator[bytes]:
    """Plain-text log stream for a local run's flow run, sent as it lands.

    The HPC branch (``run_remote._iter_console_lines``) streams
    progressively rather than waiting for the job to finish; this mirrors
    that rather than buffering a live run's whole log before responding.
    """
    async for message in _collect_logs(flow_run_id):
        yield (message + "\n").encode()


async def prefect_log_text(flow_run_id: uuid.UUID) -> str:
    """The flow run's full log so far, newline-joined, drained once.

    For callers that want the whole thing back as one string (the
    agent-resume log tail) rather than streamed.
    """
    lines = [line async for line in _collect_logs(flow_run_id)]
    return "\n".join(lines) + ("\n" if lines else "")


async def await_hpc_job_id(run_id: uuid.UUID) -> uuid.UUID | None:
    """Poll until the row's remote job is submitted, or it settles terminal.

    The launcher is keyed by the run's own id, so a submitted job's id is
    always ``run_id`` itself; ``run.git_sha`` is what the wrapper flow's
    first status write always carries, well before the job starts running,
    so its presence is the "a job exists" signal. None means the row went
    terminal without ever getting one — a submit failure — so the caller
    falls back to the wrapper flow's own Prefect logs, which carry that
    failure's context. Each tick opens its own short session rather than
    holding one across the sleep.
    """
    while True:
        with new_session() as db:
            row = db.get(Run, run_id)
            if row is None:
                return None
            if row.git_sha is not None:
                return run_id
            if row.status in TERMINAL_STATUSES:
                return None
        await asyncio.sleep(HPC_SUBMIT_POLL_INTERVAL)


async def cancel_prefect_run(flow_run_id: uuid.UUID) -> None:
    """Ask Prefect to cancel a flow run. Best-effort: a vanished run is fine.

    Setting Cancelling rather than Cancelled hands the transition to Prefect's
    own orchestration and to the flow itself, which is what actually tears
    down the snakemake process group (``process/supervise.py``'s
    ``supervise``, run from the flow's ``finally``).
    """
    async with get_client() as client:
        with contextlib.suppress(ObjectNotFound):
            await client.set_flow_run_state(flow_run_id, Cancelling())


def local_run_workflow(project: Project) -> dict[str, Any]:
    """The run's workflow tab payload (DAG, rules, jobs, errors), built from
    the run's snkmt db.

    Local-only. The stateless launcher carries no DAG/rules data, so an HPC
    run has no equivalent. Raises ``NoWorkflowDataError`` when there is no
    database yet, or snakemake has not written a workflow row into it.
    """
    db_path = snkmt_db_path(project)
    if not db_path.is_file():
        raise NoWorkflowDataError(_NO_WORKFLOW_DATA_MSG)
    data = local_workflow_db.fetch_workflow_data(db_path)
    if data.workflow is None or data.workflow_id is None:
        raise NoWorkflowDataError(_NO_WORKFLOW_DATA_MSG)

    jobs_by_rule: dict[str, list[dict[str, Any]]] = {}
    for j in data.jobs:
        jobs_by_rule.setdefault(j["rule_name"] or "", []).append(
            {
                "snakemake_id": j["snakemake_id"],
                "rule": j["rule_name"] or "",
                "status": j["status"] or "",
                "wildcards": local_workflow_db.safe_json_loads(j["wildcards"]),
                "resources": local_workflow_db.safe_json_loads(j["resources"]),
                "shellcmd": j["shellcmd"],
                "threads": j["threads"],
                "started_at": j["started_at"],
                "completed_at": j["completed_at"],
                "files": [
                    {"path": f["path"], "file_type": f["file_type"]}
                    for f in data.files_by_job.get(j["id"], [])
                ],
                "log": None,
            }
        )

    return {
        "workflow_id": data.workflow_id,
        "status": data.workflow["status"] or "",
        "started_at": data.workflow["started_at"],
        "completed_at": data.workflow["completed_at"],
        "total_job_count": data.workflow["total_job_count"] or 0,
        "jobs_finished": data.workflow["jobs_finished"] or 0,
        "rulegraph": data.rulegraph,
        "rules": [
            {
                "name": r["name"],
                "total_job_count": r["total_job_count"] or 0,
                "jobs_finished": r["jobs_finished"] or 0,
                "jobs": jobs_by_rule.get(r["name"], []),
            }
            for r in data.rules
        ],
        "errors": [
            {
                "timestamp": e["timestamp"],
                "exception": e["exception"],
                "rule": e["rule_name"],
                "traceback": e["traceback"],
            }
            for e in data.errors
        ],
    }


__all__ = [
    "HPC_SUBMIT_POLL_INTERVAL",
    "NoWorkflowDataError",
    "await_hpc_job_id",
    "cancel_prefect_run",
    "local_run_workflow",
    "prefect_log_sse",
    "prefect_log_text",
    "prefect_log_text_stream",
    "refresh_local_run",
    "snkmt_db_path",
    "sse_frame",
]
