"""The per-job child process: ``python -m pypsa_app.worker.child <kind> <ref_id>``.

Decides from the business row what the claimed job needs: a settled or missing
row only closes the job, a row past its attempts cap is settled as given up, a
RUNNING run is adopted, anything else starts. Exit code 0 means the business row
is settled (or nothing was to do); 1 means the job is left open for the worker
to release, so the next claim re-runs or adopts it.

SIGTERM raises ``WorkerStopping`` in the main thread, except inside the run
body's committed region (``run_job.stop_deferred``), which finishes first.
"""

from __future__ import annotations

import contextlib
import logging
import signal
import sys
import uuid
from typing import TYPE_CHECKING

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import RUN_ATTEMPTS_CAP, TASK_ATTEMPTS_CAP
from pypsa_app.backend.models import Run, RunStatus, Task
from pypsa_app.backend.services.runs.callback import send_pending
from pypsa_app.backend.services.runs.status import (
    REASON_WORKER_LOST,
    TERMINAL_STATUSES,
    transition,
)
from pypsa_app.backend.services.tasks.queue import TERMINAL, settle_failed
from pypsa_app.backend.tasks.run_job import (
    WorkerStopping,
    WorkflowFailedError,
    deliver_stop,
    execute_run,
    stop_deferred,
)
from pypsa_app.backend.tasks.scope import job_scope
from pypsa_app.backend.tasks.task_job import execute_task

if TYPE_CHECKING:
    from collections.abc import Sequence
    from types import FrameType

    from pypsa_app.backend.settings import JobKind

logger = logging.getLogger(__name__)

_USAGE = "usage: python -m pypsa_app.worker.child (run|task) <ref_id>"


def _on_sigterm(signum: int, frame: FrameType | None) -> None:
    del signum, frame
    deliver_stop()


def _attempts(kind: JobKind, ref_id: uuid.UUID) -> int:
    with new_session() as db:
        job = jobs.open_job(db, kind, ref_id)
        return 0 if job is None else job.attempts


def _run_job(run_id: uuid.UUID) -> int:
    with new_session() as db:
        run = db.get(Run, run_id)
        status = None if run is None else run.status
        if status is None or status in TERMINAL_STATUSES:
            jobs.mark_done(db, "run", run_id)
            db.commit()
            return 0
    attempts = _attempts("run", run_id)
    if attempts > RUN_ATTEMPTS_CAP:
        logger.warning("Run gave up after %d attempts", attempts)
        with stop_deferred():
            with new_session() as db:
                won = transition(
                    db, run_id, RunStatus.CRASHED, reason=REASON_WORKER_LOST
                )
                jobs.mark_done(db, "run", run_id)
                db.commit()
                pending = won.callback if won else None
            send_pending(pending)
        return 0
    # A FAILED or CRASHED row is settled, which is this job's outcome.
    with contextlib.suppress(WorkflowFailedError):
        execute_run(run_id, adoption=status is RunStatus.RUNNING)
    return 0


def _task_job(task_id: uuid.UUID) -> int:
    with new_session() as db:
        task = db.get(Task, task_id)
        if task is None or task.status in TERMINAL:
            jobs.mark_done(db, "task", task_id)
            db.commit()
            return 0
    attempts = _attempts("task", task_id)
    if attempts > TASK_ATTEMPTS_CAP:
        logger.warning("Task gave up after %d attempts", attempts)
        with new_session() as db:
            settle_failed(db, task_id, f"gave up after {attempts} attempts")
            db.commit()
        return 0
    execute_task(task_id)
    return 0


def main(argv: Sequence[str]) -> int:
    """Run the job named by ``argv`` (``run <ref_id>`` or ``task <ref_id>``)."""
    try:
        kind, raw_id = argv
        ref_id = uuid.UUID(raw_id)
    except ValueError:
        sys.stderr.write(f"{_USAGE}\n")
        return 2
    if kind not in ("run", "task"):
        sys.stderr.write(f"{_USAGE}\n")
        return 2
    previous = signal.signal(signal.SIGTERM, _on_sigterm)
    try:
        if kind == "run":
            with job_scope(run_id=ref_id):
                return _run_job(ref_id)
        with job_scope(task_id=ref_id):
            return _task_job(ref_id)
    except WorkerStopping:
        logger.info(
            "Stopped by the worker, the job is left for adoption",
            extra={"kind": kind, f"{kind}_id": str(ref_id)},
        )
        return 1
    except Exception:
        logger.exception(
            "Job child failed", extra={"kind": kind, f"{kind}_id": str(ref_id)}
        )
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
