"""Run claimed jobs in-process, the test stand-in for the worker loop."""

import asyncio
import logging
import uuid
from collections.abc import Callable, Sequence

from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import claim_job
from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.services.agent.resume import deliver
from pypsa_app.backend.settings import JobKind
from pypsa_app.worker.jobs.reconcile import entry as reconcile_entry
from pypsa_app.worker.jobs.run import execute_run
from pypsa_app.worker.jobs.settle import execute_settle
from pypsa_app.worker.jobs.task import execute_task

logger = logging.getLogger(__name__)


def _execute_run_job(run_id: uuid.UUID) -> object:
    """Run a claimed run job the way the worker child does, logging a failure instead of
    raising.
    """
    with new_session() as db:
        run = db.get(Run, run_id)
        adoption = run is not None and run.status is RunStatus.RUNNING
    try:
        return asyncio.run(execute_run(run_id, adoption=adoption))
    except Exception:
        logger.warning("Run %s failed", run_id, exc_info=True)
        return None


_EXECUTORS: dict[JobKind, Callable[[uuid.UUID], object]] = {
    "task": execute_task,
    "run": _execute_run_job,
    "settle": execute_settle,
    "delivery": deliver,
    "reconcile": reconcile_entry,
}


def drain_jobs(*, kinds: Sequence[JobKind] = ("task",)) -> int:
    """Claim every due job of ``kinds`` and execute it here, returning how many ran."""
    worker = uuid.uuid4()
    ran = 0
    while True:
        with new_session() as db:
            job = claim_job(db, kinds=kinds, claimed_by=worker)
            claimed = None if job is None else (job.kind, job.ref_id)
        if claimed is None:
            return ran
        kind, ref_id = claimed
        _EXECUTORS[kind](ref_id)  # type: ignore[index]
        ran += 1
