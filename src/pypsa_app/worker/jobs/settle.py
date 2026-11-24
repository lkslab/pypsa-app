"""The body of a claimed ``settle`` job, writing a study run's verdict.

Runs in the worker's child process, or in-process under test, with one commit that
also closes the job row. The settlement is idempotent on a re-run.
"""

import logging
import uuid

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import TASK_ATTEMPTS_CAP
from pypsa_app.backend.models import Run
from pypsa_app.backend.services.networks.scan import queue_record_conversion
from pypsa_app.backend.services.study.settle import settle_given_up, settle_study_run
from pypsa_app.worker.jobs.attempts import open_attempts

logger = logging.getLogger(__name__)


def execute_settle(run_id: uuid.UUID) -> None:
    """Settle run ``run_id``'s study verdict and close its job."""
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None:
            # The run was deleted while the job was open.
            logger.warning("Settle job names a run that no longer exists")
        else:
            settled = settle_study_run(db, run)
        jobs.mark_done(db, "settle", run_id)
        db.commit()
        if run is not None and settled.verdict == "pass":
            # A conversion blocked by another live run shows as `converting`.
            queue_record_conversion(db, run.project)


def entry(run_id: uuid.UUID) -> int:
    """The `settle` child: close a missing run, give up past the cap, else settle."""
    with new_session() as db:
        if db.get(Run, run_id) is None:
            jobs.mark_done(db, "settle", run_id)
            db.commit()
            return 0
    attempts = open_attempts("settle", run_id)
    if attempts > TASK_ATTEMPTS_CAP:
        logger.warning("Settle gave up after %d attempts", attempts)
        with new_session() as db:
            settle_given_up(db, run_id, attempts)
            jobs.mark_done(db, "settle", run_id)
            db.commit()
        return 0
    execute_settle(run_id)
    return 0
