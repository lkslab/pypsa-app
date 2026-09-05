"""Status mapping tables from external vocabularies to the app's coarse RunStatus.

Two systems report status in their own terms, both collapsed onto the six
RunStatus members here rather than in the callers that read them:

- Snakedispatch's JobStatus, for the HPC wrapper flow's own submit/poll loop
  (``tasks/run_hpc.py``) and the status a run starts in on submission.
- Prefect's StateType, for ``services/run_reconcile.py``'s crash-net poller,
  which reads every run — local and HPC — as a Prefect flow run. Forward-only:
  a terminal row is never re-derived from a state read after the fact.

Both tables are exhaustive over their source enum. An unmapped Snakedispatch
status is a caller bug (job dicts only ever carry known values) and raises;
an unmapped Prefect state cannot happen since ``StateType`` is a closed enum,
covered member for member below.

``apply_job_snapshot`` lives here too: it is the one place that turns a raw
Snakedispatch job dict into row mutations, used by the HPC wrapper flow
(``tasks/run_hpc.py::run_workflow_snakedispatch_flow``) at submit and on
each poll.

``bump_heartbeat`` is the liveness signal both execution flows
(``tasks/run_local.py``, ``tasks/run_hpc.py``) write while they run, for the
reconcile poller's dead-worker check.
"""

import logging
import uuid
from datetime import datetime
from typing import Any

from prefect.client.schemas.objects import StateType

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Run, RunStatus, utcnow

logger = logging.getLogger(__name__)

# Statuses where a run is finished: polling and callbacks stop, resumes fire.
TERMINAL_STATUSES = frozenset(
    {
        RunStatus.COMPLETED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
        RunStatus.CRASHED,
    }
)

# Client-facing reason strings for forced terminals, written to
# ``Run.status_reason`` by the reconcile loop's two caps and by the flows'
# own forced-terminal sites. No filesystem paths, no Prefect jargon: these
# are shown to users as-is.
REASON_NO_WORKER = "No worker picked up the run within the allowed queue time"
REASON_TIMED_OUT = "The run exceeded the maximum allowed duration and was stopped"
REASON_WORKER_LOST = "The worker executing the run stopped responding"
REASON_RECORD_LOST = "The run's execution record was lost before it reported a result"
REASON_PREPARATION_FAILED = "The workflow directory could not be prepared"
REASON_NONZERO_EXIT = "snakemake exited with code {code}"  # str.format(code=...)
REASON_JOB_UNKNOWN = "The execution backend no longer knows the job"
REASON_BACKEND_UNREACHABLE = "The execution backend stopped answering status polls"
REASON_SUBMIT_FAILED = "Submitting the job to the execution backend failed"


def bump_heartbeat(run_id: uuid.UUID) -> None:
    """Mark the run as still alive, for the reconcile poller's dead-worker check.

    Best-effort and exception-proof: a bump is a liveness signal, not part of
    the run's own result, so a failure here (a DB blip, a row that vanished)
    must never take the run down with it.
    """
    try:
        with new_session() as db:
            run = db.get(Run, run_id)
            if run is not None:
                run.heartbeat_at = utcnow()
                db.commit()
    except Exception:
        logger.warning("Failed to bump heartbeat for run %s", run_id, exc_info=True)


_JOB_STATUS_TO_COARSE: dict[str, RunStatus] = {
    "PENDING": RunStatus.QUEUED,
    "SETUP": RunStatus.RUNNING,
    "RUNNING": RunStatus.RUNNING,
    "COMPLETED": RunStatus.COMPLETED,
    "FAILED": RunStatus.FAILED,
    "ERROR": RunStatus.CRASHED,
    "CANCELLED": RunStatus.CANCELLED,
}


def coarse_from_job_status(status: str) -> RunStatus:
    """Map a Snakedispatch JobStatus value to the app's coarse RunStatus.

    Raises ValueError on anything outside JobStatus's known values, so a
    caller can choose to ignore an unrecognized status rather than crash.
    """
    try:
        return _JOB_STATUS_TO_COARSE[status]
    except KeyError:
        msg = f"Unknown Snakedispatch job status: {status!r}"
        raise ValueError(msg) from None


_PREFECT_STATE_TO_COARSE: dict[StateType, RunStatus] = {
    StateType.SCHEDULED: RunStatus.QUEUED,
    StateType.PENDING: RunStatus.QUEUED,
    StateType.PAUSED: RunStatus.QUEUED,
    StateType.RUNNING: RunStatus.RUNNING,
    StateType.CANCELLING: RunStatus.RUNNING,
    StateType.COMPLETED: RunStatus.COMPLETED,
    StateType.FAILED: RunStatus.FAILED,
    StateType.CANCELLED: RunStatus.CANCELLED,
    StateType.CRASHED: RunStatus.CRASHED,
}


def coarse_from_prefect_state(
    state_type: StateType, *, missing: bool = False
) -> RunStatus:
    """Map a Prefect flow-run StateType to the app's coarse RunStatus.

    ``missing`` is set when the poller cannot find the flow run at all (e.g.
    Prefect garbage collected it); that always reads as CRASHED regardless of
    the last known state, since there is nothing left to trust.
    """
    if missing:
        return RunStatus.CRASHED
    return _PREFECT_STATE_TO_COARSE[state_type]


# --- job snapshot application ------------------------------------------------

# Fields copied verbatim (after coercion) from a Snakedispatch job dict onto
# the row. Status is handled separately below since it needs the coarse
# mapping and the forward-only guard rather than a plain overwrite.
_SYNC_FIELDS = [
    "workflow",
    "configfile",
    "git_ref",
    "git_sha",
    "git_dirty",
    "exit_code",
    "started_at",
    "completed_at",
    "total_job_count",
    "jobs_finished",
]

_DATETIME_FIELDS = {"started_at", "completed_at"}


def _coerce(field: str, value: object) -> object:
    """Snakedispatch sends timestamps as ISO strings; the columns are TIMESTAMP.

    SQLite's DateTime type rejects strings outright (postgres coerces them), so
    parse here rather than relying on the dialect.
    """
    if field in _DATETIME_FIELDS and isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            logger.warning("Unparsable %s from Snakedispatch: %r", field, value)
            return None
    return value


# Rank of the two non-terminal coarse statuses, mirroring run_reconcile's own
# _RANK: forward-only applies between them too, not just terminal-vs-not.
_NON_TERMINAL_RANK = {RunStatus.QUEUED: 0, RunStatus.RUNNING: 1}


def _apply_status_transition(run: Run, raw_status: Any) -> None:
    """Move ``run.status`` towards what Snakedispatch reports, forward-only.

    A terminal row never reopens to a non-terminal one: a stale or
    out-of-order report arriving after the row already settled must not
    resurrect it. Terminal-to-terminal refinement (e.g. a 404 having marked
    the row CRASHED before a late FAILED report arrives) is still allowed.

    Between the two non-terminal stages, RUNNING never regresses to QUEUED
    either: the reconcile poller can already have advanced the row to
    RUNNING off the wrapper flow's own Prefect state before Snakedispatch's
    job itself has left PENDING — a queued-on-HPC job shows RUNNING once its
    wrapper flow is executing, even while every poll until the job actually
    starts keeps reporting PENDING.
    """
    if not raw_status:
        return
    try:
        new_status = coarse_from_job_status(raw_status)
    except ValueError:
        logger.warning(
            "Unknown status %r from Snakedispatch for run %s, ignoring",
            raw_status,
            run.id,
        )
        return
    if run.status in TERMINAL_STATUSES and new_status not in TERMINAL_STATUSES:
        return
    if (
        run.status not in TERMINAL_STATUSES
        and new_status not in TERMINAL_STATUSES
        and _NON_TERMINAL_RANK[new_status] < _NON_TERMINAL_RANK[run.status]
    ):
        return
    run.status = new_status


def apply_job_snapshot(run: Run, job: dict[str, Any]) -> bool:
    """Apply a Snakedispatch job dict onto a Run row. True on fresh terminal.

    Only mutates the row and leaves flushing or committing to the caller
    (``tasks/run_hpc.py``'s HPC wrapper flow, at submit and on each poll).

    Returns True exactly when the run freshly entered a terminal status on
    this call, so the caller fires a callback exactly once.
    """
    old_status = run.status
    for field in _SYNC_FIELDS:
        new_val = _coerce(field, job.get(field))
        if new_val is not None and getattr(run, field) != new_val:
            setattr(run, field, new_val)

    _apply_status_transition(run, job.get("status"))

    # The earliest run to report a git_sha sets the project's ground truth.
    # Once pinned it never moves, so guard on the pin being unset. A registered
    # project's HEAD tracks the user's own commits, so it never writes the pin.
    git_sha = job.get("git_sha")
    if (
        git_sha
        and run.project is not None
        and run.project.path is None
        and run.project.workflow_sha is None
    ):
        run.project.workflow_sha = git_sha

    return run.status in TERMINAL_STATUSES and old_status not in TERMINAL_STATUSES


# The subset of _SYNC_FIELDS a live GET may refresh without touching status:
# what the UI shows while it waits, never what decides whether it is done.
_PROGRESS_FIELDS = ["started_at", "completed_at", "total_job_count", "jobs_finished"]


def apply_job_progress(run: Run, job: dict[str, Any]) -> None:
    """Sync only progress fields (counts and timestamps) from a job dict.

    Used by ``get_run``'s HPC in-flight branch: status is the wrapper flow's
    job to write and the reconcile poller's to catch if it doesn't
    (``services/run_reconcile.py``), so a live read here only refreshes the
    counters the UI polls while it waits, never the status itself.
    """
    for field in _PROGRESS_FIELDS:
        new_val = _coerce(field, job.get(field))
        if new_val is not None and getattr(run, field) != new_val:
            setattr(run, field, new_val)


__all__ = [
    "REASON_BACKEND_UNREACHABLE",
    "REASON_JOB_UNKNOWN",
    "REASON_NONZERO_EXIT",
    "REASON_NO_WORKER",
    "REASON_PREPARATION_FAILED",
    "REASON_RECORD_LOST",
    "REASON_SUBMIT_FAILED",
    "REASON_TIMED_OUT",
    "REASON_WORKER_LOST",
    "TERMINAL_STATUSES",
    "apply_job_progress",
    "apply_job_snapshot",
    "bump_heartbeat",
    "coarse_from_job_status",
    "coarse_from_prefect_state",
]
