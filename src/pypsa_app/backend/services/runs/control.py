"""Cancel and delete for a run: settle the row, then stop the job.

``cancel_run`` only settles the row, so the response never waits on a cluster.
``stop_cancelled_run`` is the best-effort follow-up scheduled after the
response.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, NamedTuple

from pypsa_app.backend.audit import audit_admin_delete
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.services.runs import backend_registry
from pypsa_app.backend.services.runs.backend_registry import is_local_backend
from pypsa_app.backend.services.runs.callback import send_pending
from pypsa_app.backend.services.runs.compute import JobNotFoundError
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES, transition
from pypsa_app.backend.services.runs.storage import delete_run_storage
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import User
    from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
    from pypsa_app.backend.services.runs.callback import PendingCallback

logger = logging.getLogger(__name__)


def _skip_local_backend_in_server_mode(run: Run) -> bool:
    """True when this row runs on the `local` sentinel and this process is
    server mode's API, not the worker.

    In server mode the local sentinel's job lives in the worker container's
    own pid/VM namespace, not this process's, so cancelling or deleting by a
    stale pid here could hit an unrelated process on this host.
    """
    return not settings.prefect_embedded and is_local_backend(run.backend)


def stop_job(run_id: uuid.UUID) -> None:
    """Ask the run's compute backend to stop its job. Best-effort, never raises.

    A no-op when the row, project or backend row is gone, or for the local
    sentinel in server mode.
    """
    try:
        with new_session() as db:
            run = db.get(Run, run_id)
            if (
                run is None
                or run.project is None
                or run.backend is None
                or _skip_local_backend_in_server_mode(run)
            ):
                return
            backend = backend_registry.compute_backend_for(run.backend)
            workdir = str(project_dir(run.project))
        backend.cancel(str(run_id), workdir)
    except JobNotFoundError:
        logger.debug("No job to stop for run %s", run_id)
    except Exception:
        logger.warning("Backend cancel failed for run %s", run_id, exc_info=True)


def stop_cancelled_run(run_id: uuid.UUID) -> None:
    """Stop the job after a won cancel."""
    stop_job(run_id)


def _best_effort_backend_delete(run: Run, registry: BackendRegistry) -> None:
    """Ask the run's compute backend to remove its job, swallowing any failure.

    Skips the local sentinel in server mode, see
    `_skip_local_backend_in_server_mode`.
    """
    if run.project is None or _skip_local_backend_in_server_mode(run):
        return
    backend = registry.get_backend(run.backend_id)
    if backend is None:
        return
    try:
        backend.delete(str(run.id), str(project_dir(run.project)))
    except Exception:
        logger.warning("Backend delete failed for run %s", run.id, exc_info=True)


class CancelOutcome(NamedTuple):
    callback: PendingCallback | None


def cancel_run(db: Session, run: Run) -> CancelOutcome | None:
    """Settle a run CANCELLED. None when the row was already terminal."""
    won = transition(db, run.id, RunStatus.CANCELLED)
    db.commit()
    if won is None:
        return None
    return CancelOutcome(won.callback)


def schedule_cancel_followup(
    add_task: Callable[..., object], run_id: uuid.UUID, outcome: CancelOutcome
) -> None:
    """Queue the job stop and the completion callback behind a won cancel.

    ``add_task`` is a ``BackgroundTasks.add_task``.
    """
    add_task(stop_cancelled_run, run_id)
    if outcome.callback is not None:
        add_task(send_pending, outcome.callback)


def cancel_and_follow_up(
    db: Session, run: Run, *, add_task: Callable[..., object]
) -> MessageResponse:
    """Settle the run CANCELLED and queue the job stop and callback."""
    outcome = cancel_run(db, run)
    if outcome is not None:
        schedule_cancel_followup(add_task, run.id, outcome)
    return MessageResponse(message="Run cancelled")


class RunNotCancellableError(DomainError):
    """The run was not dispatched by the asking assistant session."""

    status_code = 403

    def __init__(self, run_id: uuid.UUID) -> None:
        super().__init__(
            f"run {run_id} was not started by this session; "
            "the user must cancel it from the run page"
        )


def cancel_session_run(
    db: Session, run: Run, session_id: uuid.UUID
) -> CancelOutcome | None:
    """Cancel a run only if this assistant session dispatched it."""
    if run.agent_session_id != session_id:
        raise RunNotCancellableError(run.id)
    return cancel_run(db, run)


def delete_run(db: Session, run: Run, registry: BackendRegistry) -> MessageResponse:
    """Delete a run: cancel if still active, clean up, then drop the row.

    A still-non-terminal row is settled CANCELLED first (which closes its
    job), since deleting it as-is would orphan its execution. The backend
    delete and the app-side log directory are removed regardless of status.
    Never touches the workdir either way — the row and its storage are
    bookkeeping, the workflow's own files are not.
    """
    if run.status not in TERMINAL_STATUSES:
        transition(db, run.id, RunStatus.CANCELLED)
        db.commit()

    _best_effort_backend_delete(run, registry)
    delete_run_storage(run.id)

    db.delete(run)
    db.commit()
    return MessageResponse(message="Run removed")


def admin_delete_run(
    db: Session, admin: User, run: Run, registry: BackendRegistry
) -> MessageResponse:
    """Delete any run on an admin's behalf, auditing an override."""
    audit_admin_delete(admin, run.project, "delete run")
    run_id = run.id
    response = delete_run(db, run, registry)
    logger.info("Run deleted by admin: %s by %s", run_id, admin.username)
    return response


__all__ = [
    "CancelOutcome",
    "RunNotCancellableError",
    "admin_delete_run",
    "cancel_and_follow_up",
    "cancel_run",
    "cancel_session_run",
    "delete_run",
    "stop_cancelled_run",
    "stop_job",
]
