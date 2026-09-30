"""Cancel and delete for a run: the Prefect side and the compute-backend side.

Every run, local or HPC, executes as one Prefect flow whose id is ``Run.id``
(``tasks/run_flow.py``), so stopping that flow is what actually tears down
execution either way — the flow's own ``finally`` does the process killing
(local) or the remote cancel (HPC). The ``backend.cancel``/``backend.delete``
calls here are a courtesy on top of that, best-effort: the flow's own poll
loop would eventually give up on a 404'd job regardless. Both the owner and
the admin run routes call ``cancel_run``/``delete_run`` rather than touching
Prefect or a compute backend themselves.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from prefect import get_client
from prefect.exceptions import ObjectNotFound
from prefect.states import Cancelling

from pypsa_app.backend.models import RunStatus, utcnow
from pypsa_app.backend.services.projects.workdir import project_dir
from pypsa_app.backend.services.runs.backend_registry import is_local_backend
from pypsa_app.backend.services.runs.callback import PendingCallback, pending_callback
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.backend.services.runs.storage import delete_run_storage
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Run
    from pypsa_app.backend.services.runs.backend_registry import BackendRegistry

logger = logging.getLogger(__name__)


async def cancel_prefect_run(flow_run_id: uuid.UUID) -> None:
    """Ask Prefect to cancel a flow run. Best-effort: a vanished run is fine.

    Setting Cancelling rather than Cancelled hands the transition to Prefect's
    own orchestration and to the flow itself, which is what actually tears
    down the snakemake process group through runner, run from the
    flow's ``finally``.
    """
    async with get_client() as client:
        with contextlib.suppress(ObjectNotFound):
            await client.set_flow_run_state(flow_run_id, Cancelling())


def _cancel_prefect_run_blocking(run_id: uuid.UUID) -> None:
    """Bridge into async ``cancel_prefect_run`` from sync code, loop or no loop.

    Every known caller runs on a plain OS thread with no event loop of its
    own, so ``asyncio.run`` is the common path taken below: the cancel/delete
    routes' own sync handlers get FastAPI's automatic threadpool dispatch,
    and the project/user delete cascades that reach here through
    ``services.projects.project.delete_project_cascade`` do the same
    explicitly, via ``starlette.concurrency.run_in_threadpool``, deliberately,
    so this call's own blocking ``ThreadPoolExecutor.result()`` fallback below
    never has an event loop to actually block. A caller that somehow already
    had a loop running in this thread would make ``asyncio.run`` raise
    "cannot be called from a running event loop"; the fallback bridges through
    a short-lived thread instead, so this stays safe without forcing the
    whole call chain up to the route to become async.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(cancel_prefect_run(run_id))
        return
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, cancel_prefect_run(run_id)).result()


def _best_effort_prefect_cancel(run_id: uuid.UUID) -> None:
    try:
        _cancel_prefect_run_blocking(run_id)
    except Exception:
        logger.warning("Prefect cancel failed for run %s", run_id, exc_info=True)


def _skip_local_backend_in_server_mode(run: Run) -> bool:
    """True when this row runs on the `local` sentinel and this process is
    server mode's API, not the worker.

    In server mode the local sentinel's job lives in the worker container's
    own pid/VM namespace, not this process's, so cancelling or deleting by a
    stale pid here could hit an unrelated process on this host. Prefect's own
    `Cancelling` state, chased by the flow's own `finally`, is the whole
    teardown, so a deleted run's control directory is left behind, one per
    deleted run, growing without bound. Accepted by design since the leftover
    directories are dot-hidden and small.
    """
    return not settings.is_local and is_local_backend(run.backend)


def _best_effort_backend_cancel(run: Run, registry: BackendRegistry) -> None:
    """Ask the run's compute backend to stop its job, swallowing any failure.

    A no-op once the run's project is gone (nothing left to compute the
    workdir from), its backend was never registered (an unreachable
    backend, or a run whose backend row was since deleted), or the backend
    is the local sentinel in server mode (see `_skip_local_backend_in_server_mode`).
    """
    if run.project is None or _skip_local_backend_in_server_mode(run):
        return
    backend = registry.get_backend(run.backend_id)
    if backend is None:
        return
    try:
        backend.cancel(str(run.id), str(project_dir(run.project)))
    except Exception:
        logger.warning("Backend cancel failed for run %s", run.id, exc_info=True)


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


def cancel_run(
    db: Session, run: Run, registry: BackendRegistry
) -> PendingCallback | None:
    """Cancel a run: best-effort backend and Prefect cancel, then settle.

    Keeps the row's current semantics regardless of what the flow itself is
    doing: the backend and Prefect cancels are fired unconditionally (an
    idempotent no-op against an already-terminal or already-gone job), and
    the row settles CANCELLED right here if it has not already reached a
    terminal status on its own. The flow's own ``finally`` finds a row this
    already touched terminal and stays quiet, so the callback only fires
    once. Returns the callback for the caller to send after its response
    (via ``BackgroundTasks``), or None when the row was already terminal and
    there is nothing fresh to notify about.
    """
    _best_effort_backend_cancel(run, registry)
    _best_effort_prefect_cancel(run.id)

    if run.status in TERMINAL_STATUSES:
        return None

    run.status = RunStatus.CANCELLED
    if run.completed_at is None:
        run.completed_at = utcnow()
    db.commit()
    return pending_callback(run.id, run.status, run.callback_url)


def delete_run(db: Session, run: Run, registry: BackendRegistry) -> None:
    """Delete a run: cancel if still active, clean up, then drop the row.

    A still-non-terminal row is cancelled through Prefect first, since
    deleting it without cancelling would orphan its execution. The backend
    delete and the app-side log directory are removed regardless of status.
    Never touches the workdir either way — the row and its storage are
    bookkeeping, the workflow's own files are not.
    """
    if run.status not in TERMINAL_STATUSES:
        _best_effort_prefect_cancel(run.id)

    _best_effort_backend_delete(run, registry)
    delete_run_storage(run.id)

    db.delete(run)
    db.commit()


__all__ = ["cancel_prefect_run", "cancel_run", "delete_run"]
