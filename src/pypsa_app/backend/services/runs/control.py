"""Cancel and delete for a run.

``cancel_run`` flags a held run or settles the row, so the response never waits on a
cluster. ``stop_job`` is the best-effort follow-up scheduled after the
response.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, NamedTuple

from starlette.concurrency import run_in_threadpool

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ForbiddenError, NotFoundError
from pypsa_app.backend.models import ProjectRole, Run, RunStatus
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.boards.rows import drop_board
from pypsa_app.backend.services.runs.callback import send_pending
from pypsa_app.backend.services.runs.compute import resolve_backend
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES, transition
from pypsa_app.backend.services.runs.storage import delete_run_storage
from pypsa_app.backend.workdir.paths import project_dir

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import ComputeBackendRow, User
    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.services.runs.callback import PendingCallback

logger = logging.getLogger(__name__)


async def stop_job(run_id: uuid.UUID) -> None:
    """Ask the run's compute backend to cancel and stop its job, best-effort and never
    raising, a no-op when the row, project or backend row is gone or unusable.
    """
    try:
        with new_session() as db:
            run = db.get(Run, run_id)
            if run is None or run.project is None or run.backend is None:
                return
            backend = resolve_backend(run.backend)
            workdir = str(project_dir(run.project))
        try:
            await backend.cancel(str(run_id), workdir)
        finally:
            await backend.stop()
    except NotFoundError:
        logger.debug("No job to stop for run %s", run_id)
    except Exception:
        logger.warning("Backend cancel failed for run %s", run_id, exc_info=True)


async def _best_effort_backend_delete(
    run_id: uuid.UUID, target: _Target | None
) -> None:
    """Ask the run's compute backend to remove its job, swallowing any failure."""
    if target is None:
        return
    try:
        backend = resolve_backend(target.backend)
        try:
            await backend.delete(str(run_id), target.workdir)
        finally:
            await backend.stop()
    except Exception:
        logger.warning("Backend delete failed for run %s", run_id, exc_info=True)


class _Target(NamedTuple):
    backend: ComputeBackendRow
    workdir: str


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
    schedule_callback(add_task, outcome.callback)


def schedule_callback(
    add_task: Callable[..., object], pending: PendingCallback | None
) -> None:
    """Queue a settled run's completion callback, the one seam routes queue it by."""
    if pending is not None:
        add_task(send_pending, pending)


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


def cancel_session_run(
    db: Session, access: Access, run: Run, session_id: uuid.UUID
) -> CancelOutcome | None:
    """Cancel a run only if this assistant session dispatched it."""
    require(access, ProjectRole.EDITOR)
    if run.agent_session_id != session_id:
        msg = (
            f"run {run.id} was not started by this session; "
            "the user must cancel it from the run page"
        )
        raise ForbiddenError(msg)
    return cancel_run(db, access, run)


class _Settled(NamedTuple):
    target: _Target | None
    # None without a callback_url, for a terminal run, or when another writer won.
    callback: PendingCallback | None


def _settle_for_delete(db: Session, run: Run) -> _Settled:
    """The DB half before the backend call: settle an active run CANCELLED and load
    the backend and workdir.
    """
    callback = None
    if run.status not in TERMINAL_STATUSES:
        won = transition(db, run.id, RunStatus.CANCELLED)
        db.commit()
        if won is not None:
            callback = won.callback
    if run.project is None or run.backend is None:
        return _Settled(None, callback)
    return _Settled(_Target(run.backend, str(project_dir(run.project))), callback)


def _remove_row(db: Session, run: Run) -> None:
    drop_board(db, run.project_id, "run", str(run.id))
    drop_board(db, run.project_id, "compare", str(run.id))
    db.delete(run)
    db.commit()


async def release_run(
    db: Session, run: Run, *, add_task: Callable[..., object]
) -> None:
    """Settle an active run CANCELLED, queue its callback, remove its job and logs."""
    settled = await run_in_threadpool(_settle_for_delete, db, run)
    schedule_callback(add_task, settled.callback)
    run_id = run.id

    await _best_effort_backend_delete(run_id, settled.target)
    await run_in_threadpool(delete_run_storage, run_id)


async def _delete_run(
    db: Session, run: Run, *, add_task: Callable[..., object]
) -> MessageResponse:
    """`release_run`, then remove the row."""
    await release_run(db, run, add_task=add_task)
    await run_in_threadpool(_remove_row, db, run)
    return MessageResponse(message="Run removed")


async def delete_run(
    db: Session, access: Access, run: Run, *, add_task: Callable[..., object]
) -> MessageResponse:
    """`_delete_run` for an editor of the run's project."""
    require(access, ProjectRole.EDITOR)
    return await _delete_run(db, run, add_task=add_task)


async def admin_delete_run(
    db: Session, admin: User, run: Run, *, add_task: Callable[..., object]
) -> MessageResponse:
    """Delete any run on an admin's behalf; the route's access ladder audited it."""
    run_id = run.id
    response = await _delete_run(db, run, add_task=add_task)
    logger.info("Run deleted by admin: %s by %s", run_id, admin.username)
    return response


__all__ = [
    "CancelOutcome",
    "admin_delete_run",
    "cancel_and_follow_up",
    "cancel_run",
    "cancel_session_run",
    "delete_run",
    "release_run",
    "schedule_callback",
    "stop_job",
]
