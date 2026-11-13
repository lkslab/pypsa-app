"""The `fill` job entry: one fills row run through the fetch engine."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import TASK_ATTEMPTS_CAP
from pypsa_app.backend.models import OPEN_FILL_STATUSES, FileFill
from pypsa_app.backend.services.projects.fill import run_fill
from pypsa_app.worker.jobs.attempts import open_attempts

if TYPE_CHECKING:
    import uuid

logger = logging.getLogger(__name__)


def _close(ref_id: uuid.UUID, error: str | None = None) -> None:
    """Close the job, failing a fill that is still open with `error`."""
    with new_session() as db:
        fill = db.get(FileFill, ref_id)
        if error is not None and fill is not None and fill.status in OPEN_FILL_STATUSES:
            fill.status = "failed"
            fill.error = error
        jobs.mark_done(db, "fill", ref_id)
        db.commit()


def entry(ref_id: uuid.UUID) -> int:
    """Run the fill and close the job, 0 meaning it is settled."""
    attempts = open_attempts("fill", ref_id)
    if attempts > TASK_ATTEMPTS_CAP:
        logger.warning("Fill gave up after %d attempts", attempts)
        _close(ref_id, f"gave up after {attempts} attempts")
        return 0
    asyncio.run(run_fill(ref_id))
    _close(ref_id)
    return 0
