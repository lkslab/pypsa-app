"""Enrich failed job rows with the tail of the logs their rule wrote, and
of the scheduler's own log when those name no cause.

Reads the tails through the compute backend, stores them in `RunJob.traceback`,
prefixes the cause line onto `error_message`, and sets `cause` and `cause_class`
from the evidence. A cluster job that dies before its script starts (its own
DAG build failing, a module missing, a kill by the scheduler) leaves the rule
log empty and the reason in the job's stdout file, found by its scheduler id
(`ComputeBackend.find_job_logs`). Only jobs whose event carried no plugin
evidence get here.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from pypsa_app.backend.services.runs.cause import cause_line, classify
from pypsa_app.backend.services.runs.compute import ComputeError
from pypsa_app.backend.services.runs.record import TAIL_HEADER

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from pypsa_app.backend.services.runs.record import FailedJobLogs

logger = logging.getLogger(__name__)

MAX_LOG_FILES = 3
MAX_JOB_LOG_FILES = 2
TAIL_BYTES = 4096
ENRICH_BUDGET_SECONDS = 30.0


def _capped(paths: list[str]) -> list[str]:
    """At most `MAX_LOG_FILES` paths, always keeping the last (the executor's log)."""
    if len(paths) <= MAX_LOG_FILES:
        return paths
    return [*paths[: MAX_LOG_FILES - 1], paths[-1]]


class _Tails:
    """The sections and tails one failed job's logs yield, in read order."""

    def __init__(self, backend: ComputeBackend, workdir: str) -> None:
        self.backend = backend
        self.workdir = workdir
        self.sections: list[str] = []
        self.tails: list[str] = []
        self.cause: str | None = None

    def read(self, path: str, label: str) -> None:
        tail = self.backend.read_workdir_tail(self.workdir, path, TAIL_BYTES)
        if tail is None:
            return
        self.sections.append(
            f"{TAIL_HEADER}{path} ({label}last {TAIL_BYTES} bytes) ==\n{tail}"
        )
        self.tails.append(tail)
        self.cause = self.cause or cause_line(tail)


def enrich_failed_jobs(
    backend: ComputeBackend, workdir: str, failures: Sequence[FailedJobLogs]
) -> None:
    """Fill `traceback`, `cause` and `cause_class` and prefix `error_message`
    per failed job, best-effort.

    The rule's own logs first; when they name no cause and a cluster ran the
    job, the scheduler's log for its id next. Stops once
    `ENRICH_BUDGET_SECONDS` have passed, so a slow cluster cannot stall the
    monitor tick; the skipped jobs keep their plain rows.
    """
    started = time.monotonic()

    def over_budget(skipped: int) -> bool:
        if time.monotonic() - started <= ENRICH_BUDGET_SECONDS:
            return False
        logger.warning(
            "failed job log enrichment over budget; skipping the rest",
            extra={"skipped": skipped},
        )
        return True

    def planned(failure: FailedJobLogs, tails: _Tails) -> Iterator[tuple[str, str]]:
        """(path, label) pairs to read, the scheduler's log only once the
        rule's logs have yielded no cause."""
        for raw in _capped(failure.log_paths):
            path = backend.workdir_relative(workdir, raw)
            if path is not None:
                yield path, ""
        if tails.cause is None and failure.external_jobid:
            jobid = failure.external_jobid
            for path in backend.find_job_logs(workdir, jobid)[:MAX_JOB_LOG_FILES]:
                yield path, f"scheduler job {jobid}, "

    for position, failure in enumerate(failures):
        if over_budget(len(failures) - position):
            return
        job = failure.job
        if job.traceback is not None or not (
            failure.log_paths or failure.external_jobid
        ):
            continue
        tails = _Tails(backend, workdir)
        out_of_time = False
        try:
            for path, label in planned(failure, tails):
                if over_budget(len(failures) - position):
                    out_of_time = True
                    break
                tails.read(path, label)
        except (ComputeError, OSError):
            logger.warning(
                "reading failed job logs failed; skipping enrichment",
                exc_info=True,
            )
            return
        if tails.sections:
            job.traceback = "\n".join(tails.sections)
            result = classify(
                exception=None, traceback=None, tails=tails.tails, verdict=None
            )
            job.cause = result.cause
            job.cause_class = result.cause_class
            if result.cause:
                job.error_message = f"{result.cause}\n{job.error_message}"
        if out_of_time:
            return
