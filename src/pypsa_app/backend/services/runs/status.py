"""Run status writes: the guarded ``transition`` and backend status application.

``transition`` is the one writer of an existing row's status: a guarded
conditional UPDATE, so one writer wins and one callback fires. A terminal
status also closes the run's open ``jobs`` row in the same session, so every
terminal writer (finalize, cancel, sweep, delete) frees the run's slot in one
place. ``apply_backend_status`` copies the backend's git fields and moves
QUEUED to RUNNING through it, used by the run job (``tasks/run_job.py``) at
launch and on each monitor tick. It never writes a terminal, the job's
``finalize`` does after the pull. Job counts (``total_job_count``/
``jobs_finished``) come from ``apply_events`` (``services/runs/record.py``),
projected off the events tail the job already drains.
"""

import uuid
from typing import TYPE_CHECKING, NamedTuple

from sqlalchemy import and_, func, update
from sqlalchemy.orm import Session

from pypsa_app.backend import jobs
from pypsa_app.backend.models import Run, RunStatus, utcnow
from pypsa_app.backend.services.runs.callback import (
    PendingCallback,
    pending_callback,
)
from runner.models import JobStatusResponse

if TYPE_CHECKING:
    from sqlalchemy.sql.elements import ColumnElement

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
# ``Run.status_reason`` by the reconcile sweep's caps and by the run job's own
# forced-terminal sites. No filesystem paths, these are shown to users as-is.
REASON_NO_WORKER = "No worker picked up the run within the allowed queue time"
REASON_TIMED_OUT = "The run exceeded the maximum allowed duration and was stopped"
REASON_WORKER_LOST = "The worker executing the run stopped responding"
REASON_PREPARATION_FAILED = "The workflow directory could not be prepared"
REASON_NONZERO_EXIT = "snakemake exited with code {code}"
REASON_PROCESS_DIED = "The snakemake process ended without reporting an exit code"
REASON_JOB_UNKNOWN = "The execution backend no longer knows the job"
REASON_ADOPTION_FAILED = "Monitoring could not be resumed after the run was re-adopted"
REASON_BACKEND_UNREACHABLE = "The execution backend stopped answering status polls"
REASON_SUBMIT_FAILED = "Submitting the job to the execution backend failed"


# --- backend status application ---------------------------------------------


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
    if to in TERMINAL_STATUSES:
        jobs.mark_done(db, "run", run_id)
    return Transitioned(pending_callback(run_id, to, row[0]))


def apply_backend_status(db: Session, run: Run, status: JobStatusResponse) -> None:
    """Apply a backend ``JobStatusResponse`` onto a Run row, never a terminal.

    Copies the git fields onto ``run`` and moves QUEUED to RUNNING through
    ``transition`` on a ``running`` or ``exited`` report (the job did start, and
    the pull-back that follows an exit runs as RUNNING). The caller commits. A
    ``queued`` report writes no status, and none writes a terminal. The run
    job's ``finalize`` is the one terminal writer, after the results are pulled
    back.
    """
    if status.git_sha is not None:
        run.git_sha = status.git_sha
    if status.git_dirty is not None:
        run.git_dirty = status.git_dirty

    if status.state in ("running", "exited") and run.status is RunStatus.QUEUED:
        transition(db, run.id, RunStatus.RUNNING)
        return
    db.flush()


__all__ = [
    "REASON_ADOPTION_FAILED",
    "REASON_BACKEND_UNREACHABLE",
    "REASON_JOB_UNKNOWN",
    "REASON_NONZERO_EXIT",
    "REASON_NO_WORKER",
    "REASON_PREPARATION_FAILED",
    "REASON_PROCESS_DIED",
    "REASON_SUBMIT_FAILED",
    "REASON_TIMED_OUT",
    "REASON_WORKER_LOST",
    "TERMINAL_STATUSES",
    "Transitioned",
    "apply_backend_status",
    "transition",
]
