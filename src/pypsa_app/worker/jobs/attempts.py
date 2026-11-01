"""The attempts count of a kind's open job row, shared by the child entries."""

import uuid

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.settings import JobKind


def open_attempts(kind: JobKind, ref_id: uuid.UUID) -> int:
    """How many times the open job of ``kind`` for ``ref_id`` was claimed, 0 if none."""
    with new_session() as db:
        job = jobs.open_job(db, kind, ref_id)
        return 0 if job is None else job.attempts
