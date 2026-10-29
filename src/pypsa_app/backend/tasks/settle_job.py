"""The body of a claimed ``settle`` job, writing a study run's verdict.

Runs in the worker's child process, or in-process under test, with one commit that
also closes the job row. The settlement is idempotent on a re-run.
"""

import logging
import uuid

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Run
from pypsa_app.backend.services.study.settle import settle_study_run

logger = logging.getLogger(__name__)


def execute_settle(run_id: uuid.UUID) -> None:
    """Settle run ``run_id``'s study verdict and close its job."""
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None:
            # The run was deleted while the job was open.
            logger.warning("Settle job names a run that no longer exists")
        else:
            settle_study_run(db, run)
        jobs.mark_done(db, "settle", run_id)
        db.commit()
