"""Status mapping tables from external vocabularies to the app's coarse RunStatus.

Two systems report status in their own terms, both collapsed onto the six
RunStatus members here rather than in the callers that read them:

- Snakedispatch's JobStatus, for the server-mode sync poll
  (``services/sync.py``) and the status a run starts in on submission.
- Prefect's StateType, for the run poller once local runs execute through
  Prefect flows. Forward-only: a terminal row is never re-derived from a
  state read after the fact.

Both tables are exhaustive over their source enum. An unmapped Snakedispatch
status is a caller bug (job dicts only ever carry known values) and raises;
an unmapped Prefect state cannot happen since ``StateType`` is a closed enum,
covered member for member below.

``apply_job_snapshot`` lives here too: it is the one place that turns a raw
Snakedispatch job dict into row mutations, shared by the server-mode sync
poll (``services/sync.py``) and the HPC wrapper flow
(``tasks/run_flows.py::run_workflow_snakedispatch_flow``).
"""

import logging
from datetime import datetime
from typing import Any

from prefect.client.schemas.objects import StateType

from pypsa_app.backend.models import Run, RunStatus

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


def _apply_status_transition(run: Run, raw_status: Any) -> None:
    """Move ``run.status`` towards what Snakedispatch reports, forward-only.

    A terminal row never reopens to a non-terminal one: a stale or
    out-of-order report arriving after the row already settled must not
    resurrect it. Terminal-to-terminal refinement (e.g. a 404 having marked
    the row CRASHED before a late FAILED report arrives) is still allowed.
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
    run.status = new_status


def apply_job_snapshot(run: Run, job: dict[str, Any]) -> bool:
    """Apply a Snakedispatch job dict onto a Run row. True on fresh terminal.

    Trimmed from what used to be ``services/sync.py::sync_run_from_job``: same
    field sync, same status coercion, same one-time workflow_sha pin, minus a
    ``db`` argument — this only mutates the row and leaves flushing or
    committing to the caller, since the HPC wrapper flow and the sync poll
    manage their transactions differently.

    Returns True exactly when the run freshly entered a terminal status on
    this call, so a caller fires a callback (sync.py) or raises to fail the
    flow (run_flows.py) only once.
    """
    old_status = run.status
    for field in _SYNC_FIELDS:
        new_val = _coerce(field, job.get(field))
        if new_val is not None and getattr(run, field) != new_val:
            setattr(run, field, new_val)

    _apply_status_transition(run, job.get("status"))

    # The earliest run to report a git_sha sets the project's ground truth.
    # Once pinned it never moves, so guard on the pin being unset.
    git_sha = job.get("git_sha")
    if git_sha and run.project is not None and run.project.workflow_sha is None:
        run.project.workflow_sha = git_sha

    return run.status in TERMINAL_STATUSES and old_status not in TERMINAL_STATUSES


__all__ = [
    "TERMINAL_STATUSES",
    "apply_job_snapshot",
    "coarse_from_job_status",
    "coarse_from_prefect_state",
]
