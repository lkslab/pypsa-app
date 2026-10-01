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

``transition`` is the one writer of an existing row's status: a guarded
conditional UPDATE, so one writer wins and one callback fires.
``apply_backend_status`` maps the backend's ``JobStatusResponse`` onto it, used
by the run flow (``tasks/run_flow.py``) at launch and on each monitor tick. Job counts
(``total_job_count``/``jobs_finished``) come from ``apply_events`` instead
(``services/runs/record.py``), projected off the same events tail the flow
already drains, so there is no separate progress-application entry point here.

``bump_heartbeat`` is the liveness signal the run flow (``tasks/run_flow.py``)
writes while it runs, for the reconcile poller's dead-worker check.
"""

import logging
import uuid
from typing import TYPE_CHECKING, NamedTuple

from prefect.client.schemas.objects import StateType
from sqlalchemy import and_, func, select, update
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Run, RunStatus, utcnow
from pypsa_app.backend.services.runs.callback import (
    PendingCallback,
    pending_callback,
)
from runner.models import JobStatusResponse

if TYPE_CHECKING:
    from sqlalchemy.sql.elements import ColumnElement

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


class Transitioned(NamedTuple):
    """The guard matched, so this writer won."""

    callback: PendingCallback | None  # None when the run has no callback_url


def transition(
    db: Session,
    run_id: uuid.UUID,
    to: RunStatus,
    *,
    reason: str | None = None,
    exit_code: int | None = None,
    only_from: RunStatus | None = None,
    backfill_started: bool = False,
) -> Transitioned | None:
    """Move a run to RUNNING or a terminal status, if the guard still holds.

    The guard depends on the target: RUNNING only from QUEUED, a terminal only
    from a non-terminal status. ``only_from`` narrows it further to one source
    status. None when the guard did not match. Never commits. Reason and exit
    code are written as given, None included. Refreshes the caller's ``Run``
    either way.

    ``started_at`` is stamped when moving to RUNNING. A terminal write leaves
    it alone unless ``backfill_started`` is set, which only a backend report
    does: the job genuinely ran, even if no RUNNING tick saw it.
    """
    if to is RunStatus.QUEUED:
        msg = "transition() never moves a run to QUEUED"
        raise ValueError(msg)
    now = utcnow()
    values: dict[str, object] = {"status": to}
    if to is RunStatus.RUNNING or backfill_started:
        values["started_at"] = func.coalesce(Run.started_at, now)
    guard: ColumnElement[bool]
    if to in TERMINAL_STATUSES:
        guard = Run.status.not_in(TERMINAL_STATUSES)
        values |= {
            "completed_at": now,
            "exit_code": exit_code,
            "status_reason": reason,
            "concurrency_lease_id": None,
        }
    else:
        guard = Run.status == RunStatus.QUEUED
    if only_from is not None:
        guard = and_(guard, Run.status == only_from)
    # Autoflush is off, so push pending changes before the UPDATE.
    db.flush()
    row = db.execute(
        update(Run)
        .where(Run.id == run_id, guard)
        .values(**values)
        .returning(Run.callback_url)
        .execution_options(synchronize_session=False)
    ).first()
    instance = db.identity_map.get(db.identity_key(Run, run_id))
    if instance is not None:
        db.refresh(instance)
    if row is None:
        return None
    return Transitioned(pending_callback(run_id, to, row[0]))


def apply_backend_status(
    db: Session, run: Run, status: JobStatusResponse
) -> PendingCallback | None:
    """Apply a backend ``JobStatusResponse`` onto a Run row.

    Copies the git fields onto ``run`` and writes any status move through
    ``transition``. The caller commits. A ``queued`` report never writes.
    Returns the callback when this call won a terminal move.
    """
    new_status = _coarse_from_backend_state(status)
    if new_status is None:
        logger.warning(
            "Unrecognized backend status %r for run %s, ignoring", status, run.id
        )

    if status.git_sha is not None:
        run.git_sha = status.git_sha
    if status.git_dirty is not None:
        run.git_dirty = status.git_dirty

    if new_status is RunStatus.RUNNING and run.status is RunStatus.QUEUED:
        transition(db, run.id, RunStatus.RUNNING)
        return None
    if new_status in TERMINAL_STATUSES and run.status not in TERMINAL_STATUSES:
        exit_code = status.exit_code
        reason = None
        if new_status is RunStatus.FAILED:
            reason = (
                REASON_PROCESS_DIED
                if exit_code is None
                else status.reason or REASON_NONZERO_EXIT.format(code=exit_code)
            )
        won = transition(
            db,
            run.id,
            new_status,
            reason=reason,
            exit_code=exit_code,
            backfill_started=True,
        )
        return won.callback if won else None
    db.flush()
    return None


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
    "Transitioned",
    "apply_backend_status",
    "bump_heartbeat",
    "coarse_from_prefect_state",
    "transition",
]
