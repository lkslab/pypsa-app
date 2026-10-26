"""Cancel and delete for a run.

``cancel_run`` flags a held run or settles the row, so the response never waits on a
cluster. ``stop_job`` is the best-effort follow-up scheduled after the
response.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, NamedTuple

from sqlalchemy import delete

from pypsa_app.backend import jobs
from pypsa_app.backend.audit import audit_admin_delete
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import BoardChart, ProjectRole, Run, RunStatus
from pypsa_app.backend.policy import require
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.services.runs import backend_registry
from pypsa_app.backend.services.runs.callback import send_pending
from pypsa_app.backend.services.runs.compute import JobNotFoundError
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES, transition
from pypsa_app.backend.services.runs.storage import delete_run_storage

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import User
    from pypsa_app.backend.policy import Access
    from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
    from pypsa_app.backend.services.runs.callback import PendingCallback

logger = logging.getLogger(__name__)


def stop_job(run_id: uuid.UUID) -> None:
    """Ask the run's compute backend to stop its job, best-effort and never raising, a
    no-op when the row, project or backend row is gone.
    """
    try:
        with new_session() as db:
            run = db.get(Run, run_id)
            if run is None or run.project is None or run.backend is None:
                return
            backend = backend_registry.compute_backend_for(run.backend)
            workdir = str(project_dir(run.project))
        backend.cancel(str(run_id), workdir)
    except JobNotFoundError:
        logger.debug("No job to stop for run %s", run_id)
    except Exception:
        logger.warning("Backend cancel failed for run %s", run_id, exc_info=True)


def _best_effort_backend_delete(run: Run, registry: BackendRegistry) -> None:
    """Ask the run's compute backend to remove its job, swallowing any failure."""
    if run.project is None:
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
    # False when the worker holds the run and settles the row itself.
    settled: bool


def cancel_run(db: Session, access: Access, run: Run) -> CancelOutcome | None:
    """Cancel a run, None when the row was already terminal.

    A run whose job a worker holds only gets the cancel flag and the worker settles it,
    any other run is settled CANCELLED here.
    """
    require(access, ProjectRole.EDITOR)
    target = jobs.request_cancel(db, "run", run.id)
    if target.held:
        db.commit()
        return CancelOutcome(None, settled=False)
    won = transition(db, run.id, RunStatus.CANCELLED)
    db.commit()
    if won is None:
        return None
    return CancelOutcome(won.callback, settled=True)


def schedule_cancel_followup(
    add_task: Callable[..., object], run_id: uuid.UUID, outcome: CancelOutcome
) -> None:
    """Queue the job stop and the completion callback behind a settled cancel,
    ``add_task`` being a ``BackgroundTasks.add_task``.
    """
    if not outcome.settled:
        return
    add_task(stop_job, run_id)
    if outcome.callback is not None:
        add_task(send_pending, outcome.callback)


def cancel_and_follow_up(
    db: Session, access: Access, run: Run, *, add_task: Callable[..., object]
) -> MessageResponse:
    """Cancel the run and queue the job stop and callback once it is settled."""
    outcome = cancel_run(db, access, run)
    if outcome is None:
        return MessageResponse(message="Run already finished")
    schedule_cancel_followup(add_task, run.id, outcome)
    if not outcome.settled:
        return MessageResponse(message="Run cancellation requested")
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
    db: Session, access: Access, run: Run, session_id: uuid.UUID
) -> CancelOutcome | None:
    """Cancel a run only if this assistant session dispatched it."""
    require(access, ProjectRole.EDITOR)
    if run.agent_session_id != session_id:
        raise RunNotCancellableError(run.id)
    return cancel_run(db, access, run)


def delete_run(db: Session, run: Run, registry: BackendRegistry) -> MessageResponse:
    """Delete a run, settling it CANCELLED first if still active, then removing its
    backend job and log directory.

    Never touches the workdir.
    """
    if run.status not in TERMINAL_STATUSES:
        transition(db, run.id, RunStatus.CANCELLED)
        db.commit()

    _best_effort_backend_delete(run, registry)
    delete_run_storage(run.id)

    # The run's Inputs and Compare boards go with it (lkslab/pypsa-app#496).
    db.execute(
        delete(BoardChart).where(
            BoardChart.scope_kind.in_(("run", "compare")),
            BoardChart.scope_id == str(run.id),
        )
    )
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
    "stop_job",
]
