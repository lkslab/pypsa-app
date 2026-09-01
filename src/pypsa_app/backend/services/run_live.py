"""Live surfaces for a local (Prefect-executed) run: logs, cancel, workflow tab.

A local run's ``Run.id`` is the id of the Prefect flow run executing it
(``services/run_dispatch.py``), and its progress lives in two places the app
DB does not: Prefect holds the log lines, and the run's app-private snkmt
database holds job/rule counts and the DAG. Nothing here ever writes a log
line into the app DB; these functions read the two live sources on demand,
the same way ``api/routes/runs.py`` already does for an HPC run's
Snakedispatch client.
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

from pypsa_app.backend.services.project_workdir import (
    snkmt_db_path as _project_snkmt_db_path,
)
from snakedispatch import snkmt

if TYPE_CHECKING:
    import uuid
    from collections.abc import AsyncIterator
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Run

logger = logging.getLogger(__name__)

# How often the log pollers re-check Prefect while a flow run is still going,
# and while draining once it has settled.
_LOG_POLL_INTERVAL = 0.5
# Ceiling on how long the drain phase waits for a flow's final log batch to
# land after its flow run reads terminal, before giving up on it. Generous
# past the API log handler's default batch interval (2s): local runs share
# this process with everything else the app is doing, so the handler's send
# can be delayed by unrelated load, not just its own batching.
_DRAIN_TIMEOUT = 10.0


class NoWorkflowDataError(Exception):
    """No snkmt workflow data exists yet for this run's project."""


def snkmt_db_path(project_id: uuid.UUID) -> Path:
    """The snkmt database this project's latest local run logs into."""
    return _project_snkmt_db_path(project_id)


def refresh_local_run(run: Run, db: Session) -> None:
    """Pull job counts for a live local run from its snkmt database.

    A local run's row is only ever pushed to by the flow itself, at start and
    at completion (``tasks/run_flows.py``); the counts a caller sees while it
    is still running come from reading the database the flow is writing into,
    same as ``_read_counts`` there. Silently a no-op before the database
    exists or while it is unreadable — a run with no counts yet is still a
    perfectly good QUEUED or RUNNING row.
    """
    if run.project_id is None:
        return
    db_path = snkmt_db_path(run.project_id)
    if not db_path.is_file():
        return
    try:
        counts = snkmt.fetch_workflow_counts(db_path)
    except (sqlite3.Error, OSError):
        logger.warning("Could not read snkmt counts for run %s", run.id, exc_info=True)
        return
    if counts is None:
        return
    total, finished = counts
    if (run.total_job_count, run.jobs_finished) != (total, finished):
        run.total_job_count, run.jobs_finished = total, finished
        db.commit()


async def _collect_logs(flow_run_id: uuid.UUID) -> AsyncIterator[str]:
    """Poll Prefect for this flow run's log lines as they land.

    Runs to completion exactly once: stops after the flow run reaches a
    terminal state and a drain phase turns up nothing further, which is what
    lets both the SSE stream and the one-shot text read share this loop.

    A local run's flow executes on a daemon thread in this same process
    (``tasks/serving.py``), sharing its Prefect API log handler. That handler
    batches lines before sending them, so a line written right as the flow
    settles can still be unsent by the time the flow run's state reads
    terminal — the drain phase keeps polling for it rather than trusting that
    one read after terminal is already the whole log.
    """
    log_filter = LogFilter(flow_run_id=LogFilterFlowRunId(any_=[flow_run_id]))
    async with get_client() as client:
        sent = 0
        while True:
            logs = await client.read_logs(
                log_filter=log_filter, sort=LogSort.TIMESTAMP_ASC
            )
            for log in logs[sent:]:
                yield log.message
            sent = len(logs)

            try:
                flow_run = await client.read_flow_run(flow_run_id)
            except ObjectNotFound:
                return
            if flow_run.state is not None and flow_run.state.is_final():
                break
            await asyncio.sleep(_LOG_POLL_INTERVAL)

        deadline = time.monotonic() + _DRAIN_TIMEOUT
        while True:
            await asyncio.sleep(_LOG_POLL_INTERVAL)
            logs = await client.read_logs(
                log_filter=log_filter, sort=LogSort.TIMESTAMP_ASC
            )
            new = logs[sent:]
            for log in new:
                yield log.message
            sent = len(logs)
            # A batch just landed, or there was never going to be one for a
            # run with no log lines at all; either way, nothing pending.
            if new or time.monotonic() >= deadline:
                return


async def prefect_log_sse(flow_run_id: uuid.UUID) -> AsyncIterator[bytes]:
    """SSE-framed log stream for a local run's flow run.

    Framed the same way the demo fixture and Snakedispatch's own stream are:
    one ``data:`` line per log line, a trailing ``event: done`` once the flow
    run has settled and every line up to that point has been sent.
    """
    async for line in _collect_logs(flow_run_id):
        yield f"data: {line}\n\n".encode()
    yield b"event: done\ndata: \n\n"


async def prefect_log_text(flow_run_id: uuid.UUID) -> str:
    """The flow run's full log so far, newline-joined, drained once."""
    lines = [line async for line in _collect_logs(flow_run_id)]
    return "\n".join(lines) + ("\n" if lines else "")


async def cancel_prefect_run(flow_run_id: uuid.UUID) -> None:
    """Ask Prefect to cancel a flow run. Best-effort: a vanished run is fine.

    Setting Cancelling rather than Cancelled hands the transition to Prefect's
    own orchestration and to the flow itself, which is what actually tears
    down the snakemake process group (``tasks/run_flows.py``'s
    ``_terminate_group``, run from the flow's ``finally``).
    """
    async with get_client() as client:
        with contextlib.suppress(ObjectNotFound):
            await client.set_flow_run_state(flow_run_id, Cancelling())


def local_run_workflow(project_id: uuid.UUID) -> dict[str, Any]:
    """The ``get_job_workflow`` payload shape, built from the run's snkmt db.

    Mirrors ``SnakedispatchClient.get_job_workflow``'s response so the
    frontend's workflow tab needs no local-vs-HPC branching. Raises
    ``NoWorkflowDataError`` when there is no database yet, or snakemake has
    not written a workflow row into it yet.
    """
    db_path = snkmt_db_path(project_id)
    if not db_path.is_file():
        raise NoWorkflowDataError
    data = snkmt.fetch_workflow_data(db_path)
    if data.workflow is None or data.workflow_id is None:
        raise NoWorkflowDataError

    jobs_by_rule: dict[str, list[dict[str, Any]]] = {}
    for j in data.jobs:
        jobs_by_rule.setdefault(j["rule_name"] or "", []).append(
            {
                "snakemake_id": j["snakemake_id"],
                "rule": j["rule_name"] or "",
                "status": j["status"] or "",
                "wildcards": snkmt.safe_json_loads(j["wildcards"]),
                "resources": snkmt.safe_json_loads(j["resources"]),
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
    "NoWorkflowDataError",
    "cancel_prefect_run",
    "local_run_workflow",
    "prefect_log_sse",
    "prefect_log_text",
    "refresh_local_run",
    "snkmt_db_path",
]
