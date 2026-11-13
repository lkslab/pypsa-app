"""Run claimed jobs in-process, the test stand-in for the worker loop."""

import asyncio
import logging
import uuid
from collections.abc import Callable, Sequence

from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import claim_job
from pypsa_app.backend.models import Project, Run, RunStatus
from pypsa_app.backend.services.agent.resume import deliver
from pypsa_app.backend.services.projects.workflow import clone_workflow
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.backend.settings import JobKind
from pypsa_app.worker.jobs.clone import entry as clone_entry
from pypsa_app.worker.jobs.fill import entry as fill_entry
from pypsa_app.worker.jobs.reconcile import entry as reconcile_entry
from pypsa_app.worker.jobs.run import execute_run
from pypsa_app.worker.jobs.settle import execute_settle
from tests.support.waiting import wait_for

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
    "run": _execute_run_job,
    "settle": execute_settle,
    "delivery": deliver,
    "reconcile": reconcile_entry,
    "clone": clone_entry,
    "fill": fill_entry,
}


def run_clone(project_id: uuid.UUID, url: str, ref: str | None) -> str:
    """Record the clone request on the project row, run the clone, return the sha."""
    with new_session() as db:
        project = db.get(Project, project_id)
        assert project is not None
        project.workflow_url = url
        project.workflow_ref = ref
        db.commit()
    return clone_workflow(project_id)


def drain_jobs(*, kinds: Sequence[JobKind] = ("clone",)) -> int:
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


def terminal_run(run_id: uuid.UUID, *, timeout: float = 30.0) -> Run:
    """Drain the run and settle jobs until the run row is terminal, then return it."""

    def _settled() -> Run | None:
        drain_jobs(kinds=("run", "settle"))
        with new_session() as db:
            row = db.get(Run, run_id)
            assert row is not None, f"run {run_id} does not exist"
            if row.status not in TERMINAL_STATUSES:
                return None
            db.expunge(row)
            return row

    return wait_for(_settled, timeout=timeout, message=f"run {run_id} never settled")
