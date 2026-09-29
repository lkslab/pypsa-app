"""Status mapping tables from external vocabularies to the app's coarse RunStatus.

Two systems report status in their own terms, both collapsed onto the six
RunStatus members here rather than in the callers that read them:

- The backend's job state (``queued``/``running``/``exited``), read by the
  one run flow (``tasks/run_flow.py``) at launch and on every monitor tick.
- Prefect's StateType, for ``services/runs/reconcile.py``'s crash-net poller,
  which reads every run as a Prefect flow run. Forward-only: a terminal row
  is never re-derived from a state read after the fact.

The Prefect table is exhaustive over its source enum. An unmapped Prefect
state cannot happen since ``StateType`` is a closed enum, covered member for
member below.

``apply_backend_status`` lives here too. It is the one place that turns the
backend's ``JobStatusResponse`` into row mutations, used by the run flow
(``tasks/run_flow.py``) at launch and on each monitor tick. Job counts
(``total_job_count``/``jobs_finished``) come from ``apply_events`` instead
(``services/runs/record.py``), projected off the same events tail the flow
already drains, so there is no separate progress-application entry point here.

``bump_heartbeat`` is the liveness signal the run flow (``tasks/run_flow.py``)
writes while it runs, for the reconcile poller's dead-worker check.
"""

import logging
import uuid

from prefect.client.schemas.objects import StateType
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Run, RunStatus, utcnow
from runner.models import JobStatusResponse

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


def active_run_ids(
    db: Session, project_id: uuid.UUID
) -> list[tuple[uuid.UUID, RunStatus]]:
    """The runs of a project that have not reached a terminal status, oldest
    first, with their status. A bundle submission refuses to touch the
    checkout while one exists."""
    rows = db.execute(
        select(Run.id, Run.status)
        .where(Run.project_id == project_id, Run.status.notin_(TERMINAL_STATUSES))
        .order_by(Run.created_at.asc())
    ).all()
    return [(row[0], row[1]) for row in rows]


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
REASON_ADOPTION_FAILED = "Monitoring could not be resumed after the run was re-adopted"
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


# --- backend status application ---------------------------------------------

# Rank of the two non-terminal coarse statuses, mirroring reconcile's own
# _RANK. Forward-only applies between them too, not just terminal-vs-not.
_NON_TERMINAL_RANK = {RunStatus.QUEUED: 0, RunStatus.RUNNING: 1}

_STATE_TO_NON_TERMINAL = {
    "queued": RunStatus.QUEUED,
    "running": RunStatus.RUNNING,
}


def _coarse_from_backend_state(status: JobStatusResponse) -> RunStatus | None:
    """Map one backend ``JobStatusResponse`` to a coarse RunStatus.

    ``exited`` needs the exit code alongside the state to tell COMPLETED from
    FAILED. None means an unrecognized state, a backend-side bug rather than
    something worth crashing the caller over — unreachable today since
    ``JobState`` is a closed Literal, but kept as a defensive fallback.
    """
    if status.state in _STATE_TO_NON_TERMINAL:
        return _STATE_TO_NON_TERMINAL[status.state]
    if status.state == "exited":
        return RunStatus.COMPLETED if status.exit_code == 0 else RunStatus.FAILED
    return None


def _apply_status_transition(run: Run, status: JobStatusResponse) -> bool:
    """Move ``run.status`` towards what the backend reports, forward-only.

    A terminal row never moves again, whether the new report is non-terminal
    or itself terminal: a stale or out-of-order report arriving after the row
    already settled must not resurrect it, and must not overwrite a settled
    outcome either (e.g. a cancelled run's remote job dying under the SIGTERM
    before the backend's next poll observes it, reporting ``exited`` with no
    exit code, must not flip CANCELLED to FAILED).

    RUNNING also never regresses to QUEUED. The reconcile poller no longer
    advances a row to RUNNING on its own, so a queued-on-HPC job's row now
    stays QUEUED until the remote job itself actually starts; this guard is
    what still protects a row that reached RUNNING some other way (a stale
    or reordered report) from being pushed back to QUEUED underneath it.

    Returns True exactly when the run freshly entered a terminal status.
    """
    new_status = _coarse_from_backend_state(status)
    if new_status is None:
        logger.warning(
            "Unrecognized backend status %r for run %s, ignoring", status, run.id
        )
        return False
    old_status = run.status
    if old_status in TERMINAL_STATUSES:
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
        exit_code = status.exit_code
        run.exit_code = exit_code
        if new_status is RunStatus.FAILED:
            run.status_reason = (
                REASON_PROCESS_DIED
                if exit_code is None
                else REASON_NONZERO_EXIT.format(code=exit_code)
            )
    return fresh_terminal


def apply_backend_status(run: Run, status: JobStatusResponse) -> bool:
    """Apply a backend ``JobStatusResponse`` onto a Run row.

    Only mutates the row and leaves flushing or committing to the caller
    (``tasks/run_flow.py``, at launch and on each monitor tick).

    Returns True exactly when the run freshly entered a terminal status on
    this call, so the caller fires a callback exactly once.
    """
    fresh_terminal = _apply_status_transition(run, status)

    if status.git_sha is not None:
        run.git_sha = status.git_sha
    if status.git_dirty is not None:
        run.git_dirty = status.git_dirty

    # The earliest run to report a git_sha sets the project's ground truth.
    # Once pinned it never moves, so guard on the pin being unset. A registered
    # project's HEAD tracks the user's own commits, so it never writes the pin.
    if (
        status.git_sha
        and run.project is not None
        and run.project.path is None
        and run.project.workflow_sha is None
    ):
        run.project.workflow_sha = status.git_sha

    return fresh_terminal


__all__ = [
    "REASON_ADOPTION_FAILED",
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
    "apply_backend_status",
    "bump_heartbeat",
    "coarse_from_prefect_state",
]
