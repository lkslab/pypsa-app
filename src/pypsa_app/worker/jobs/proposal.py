"""The `proposal` job entry: re-deliver a cluster run's undelivered proposal.

A store-mode run whose delivery failed ends terminal with `published: false` and one
of these jobs open. A failure exits failed and the worker holds the job back by its
backoff, until the cluster's proposal lands or the backend reports there is none.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Run
from pypsa_app.backend.services.projects.publish import settle_run_version
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.worker.jobs.run import RunNotFoundError, _resolve_backend

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.services.runs.compute import ProposalState

logger = logging.getLogger(__name__)


async def _deliver(
    run_id: uuid.UUID, backend_id: uuid.UUID, workdir: str
) -> ProposalState:
    backend = _resolve_backend(backend_id)
    try:
        return await backend.deliver_proposal(str(run_id), workdir)
    finally:
        await backend.stop()


def _outcome(run_id: uuid.UUID) -> int:
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None or run.published is not False:
            jobs.mark_done(db, "proposal", run_id)
            db.commit()
            return jobs.Outcome.SETTLED
        if run.backend_id is None or run.project is None:
            msg = f"run {run_id} has no backend or project to deliver from"
            raise RunNotFoundError(msg)
        backend_id = run.backend_id
        workdir = str(project_dir(run.project))
    state = asyncio.run(_deliver(run_id, backend_id, workdir))
    if state == "pending":
        return jobs.Outcome.FAILED
    if state == "delivered":
        settle_run_version(run_id)
    else:
        with new_session() as db:
            row = db.get(Run, run_id)
            if row is not None:
                row.published = None
            db.commit()
    with new_session() as db:
        jobs.mark_done(db, "proposal", run_id)
        db.commit()
    return jobs.Outcome.SETTLED


def entry(run_id: uuid.UUID) -> int:
    """Deliver the run's proposal and close the job, returning settled or failed."""
    try:
        return _outcome(run_id)
    except Exception:
        logger.exception(
            "Delivering the proposal failed, the worker retries after its backoff",
            extra={"run_id": str(run_id)},
        )
        return jobs.Outcome.FAILED
