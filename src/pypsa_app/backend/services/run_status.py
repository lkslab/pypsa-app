"""Status mapping tables from external vocabularies to the app's coarse RunStatus.

Two systems report status in their own terms, both collapsed onto the six
RunStatus members here rather than in the callers that read them:

- The launcher's job state (``queued``/``running``/``exited``), for the HPC
  wrapper flow's own submit/poll loop (``tasks/run_hpc.py``) and the status a
  run starts in on submission.
- Prefect's StateType, for ``services/run_reconcile.py``'s crash-net poller,
  which reads every run — local and HPC — as a Prefect flow run. Forward-only:
  a terminal row is never re-derived from a state read after the fact.

The Prefect table is exhaustive over its source enum: an unmapped Prefect
state cannot happen since ``StateType`` is a closed enum, covered member for
member below.

``apply_launcher_status`` lives here too: it is the one place that turns a raw
launcher ``JobStatusResponse`` dict into row mutations, used by the HPC
wrapper flow (``tasks/run_hpc.py::run_workflow_snakedispatch_flow``) at submit
and on each poll. ``apply_progress`` is the separate, narrower sibling for the
job counts a live read gets off the events tail, which the launcher's status
response does not carry.

``bump_heartbeat`` is the liveness signal both execution flows
(``tasks/run_local.py``, ``tasks/run_hpc.py``) write while they run, for the
reconcile poller's dead-worker check.
"""

import logging
import uuid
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
# own forced-terminal sites. No filesystem paths or Prefect jargon, these
# are shown to users as-is.
REASON_NO_WORKER = "No worker picked up the run within the allowed queue time"
REASON_TIMED_OUT = "The run exceeded the maximum allowed duration and was stopped"
REASON_WORKER_LOST = "The worker executing the run stopped responding"
REASON_RECORD_LOST = "The run's execution record was lost before it reported a result"
REASON_PREPARATION_FAILED = "The workflow directory could not be prepared"
REASON_NONZERO_EXIT = "snakemake exited with code {code}"
REASON_PROCESS_DIED = "The snakemake process ended without reporting an exit code"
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


# --- launcher status application ---------------------------------------------

# Rank of the two non-terminal coarse statuses, mirroring run_reconcile's own
# _RANK: forward-only applies between them too, not just terminal-vs-not.
_NON_TERMINAL_RANK = {RunStatus.QUEUED: 0, RunStatus.RUNNING: 1}

_STATE_TO_NON_TERMINAL = {
    "queued": RunStatus.QUEUED,
    "running": RunStatus.RUNNING,
}


def _coarse_from_launcher_state(status: dict[str, Any]) -> RunStatus | None:
    """Map one launcher ``JobStatusResponse`` dict to a coarse RunStatus.

    ``exited`` needs the exit code alongside the state to tell COMPLETED from
    FAILED, so this reads the whole dict rather than just the ``state`` key.
    None means an unrecognized state, a launcher-side bug rather than
    something worth crashing the caller over.
    """
    state = status.get("state")
    if state in _STATE_TO_NON_TERMINAL:
        return _STATE_TO_NON_TERMINAL[state]
    if state == "exited":
        return RunStatus.COMPLETED if status.get("exit_code") == 0 else RunStatus.FAILED
    return None


def _apply_status_transition(run: Run, status: dict[str, Any]) -> bool:
    """Move ``run.status`` towards what the launcher reports, forward-only.

    A terminal row never reopens to a non-terminal one: a stale or
    out-of-order report arriving after the row already settled must not
    resurrect it. Terminal-to-terminal refinement (e.g. a 404 having marked
    the row CRASHED before a late FAILED report arrives) is still allowed.

    Between the two non-terminal stages, RUNNING never regresses to QUEUED
    either: the reconcile poller can already have advanced the row to
    RUNNING off the wrapper flow's own Prefect state before the remote job
    itself has left the queue — a queued-on-HPC job shows RUNNING once its
    wrapper flow is executing, even while every poll until the job actually
    starts keeps reporting ``queued``.

    Returns True exactly when the run freshly entered a terminal status.
    """
    new_status = _coarse_from_launcher_state(status)
    if new_status is None:
        logger.warning(
            "Unrecognized launcher status %r for run %s, ignoring", status, run.id
        )
        return False
    old_status = run.status
    if old_status in TERMINAL_STATUSES and new_status not in TERMINAL_STATUSES:
        return False
    if (
        old_status not in TERMINAL_STATUSES
        and new_status not in TERMINAL_STATUSES
        and _NON_TERMINAL_RANK[new_status] < _NON_TERMINAL_RANK[old_status]
    ):
        return False

    run.status = new_status
    if new_status is RunStatus.RUNNING and run.started_at is None:
        run.started_at = utcnow()

    fresh_terminal = (
        new_status in TERMINAL_STATUSES and old_status not in TERMINAL_STATUSES
    )
    if fresh_terminal:
        if run.started_at is None:
            run.started_at = utcnow()
        run.completed_at = utcnow()
        exit_code = status.get("exit_code")
        run.exit_code = exit_code
        if new_status is RunStatus.FAILED:
            run.status_reason = (
                REASON_PROCESS_DIED
                if exit_code is None
                else REASON_NONZERO_EXIT.format(code=exit_code)
            )
    return fresh_terminal


def apply_launcher_status(run: Run, status: dict[str, Any]) -> bool:
    """Apply a launcher ``JobStatusResponse`` dict onto a Run row.

    Only mutates the row and leaves flushing or committing to the caller
    (``tasks/run_hpc.py``'s HPC wrapper flow, at submit and on each poll).

    Returns True exactly when the run freshly entered a terminal status on
    this call, so the caller fires a callback exactly once.
    """
    fresh_terminal = _apply_status_transition(run, status)

    git_sha = status.get("git_sha")
    if git_sha is not None:
        run.git_sha = git_sha
    git_dirty = status.get("git_dirty")
    if git_dirty is not None:
        run.git_dirty = git_dirty

    # The earliest run to report a git_sha sets the project's ground truth.
    # Once pinned it never moves, so guard on the pin being unset. A registered
    # project's HEAD tracks the user's own commits, so it never writes the pin.
    if (
        git_sha
        and run.project is not None
        and run.project.path is None
        and run.project.workflow_sha is None
    ):
        run.project.workflow_sha = git_sha

    return fresh_terminal


def apply_progress(run: Run, done: int, total: int) -> None:
    """Sync job counts read off a run's events tail.

    Used by ``get_run``'s HPC in-flight branch: status is the wrapper flow's
    job to write and the reconcile poller's to catch if it doesn't
    (``services/run_reconcile.py``), so a live read here only refreshes the
    counters the UI polls while it waits, never the status itself.
    """
    run.jobs_finished = done
    run.total_job_count = total


__all__ = [
    "REASON_BACKEND_UNREACHABLE",
    "REASON_JOB_UNKNOWN",
    "REASON_NONZERO_EXIT",
    "REASON_NO_WORKER",
    "REASON_PREPARATION_FAILED",
    "REASON_PROCESS_DIED",
    "REASON_RECORD_LOST",
    "REASON_SUBMIT_FAILED",
    "REASON_TIMED_OUT",
    "REASON_WORKER_LOST",
    "TERMINAL_STATUSES",
    "apply_launcher_status",
    "apply_progress",
    "bump_heartbeat",
    "coarse_from_prefect_state",
]
