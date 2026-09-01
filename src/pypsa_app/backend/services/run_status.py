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
"""

from prefect.client.schemas.objects import StateType

from pypsa_app.backend.models import RunStatus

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


__all__ = [
    "TERMINAL_STATUSES",
    "coarse_from_job_status",
    "coarse_from_prefect_state",
]
