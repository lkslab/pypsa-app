"""Enrich failed job rows with the tail of the logs their rule wrote, and
of the scheduler's own log when those name no cause.

Reads the tails through the compute backend, stores them in `RunJob.traceback`
and prefixes the cause line onto `error_message`. A cluster job that dies
before its script starts (its own DAG build failing, a module missing, a
kill by the scheduler) leaves the rule log empty and the reason in the
job's stdout file, found by its scheduler id (`ComputeBackend.find_job_logs`).
"""

from __future__ import annotations

import logging
import re
import time
from typing import TYPE_CHECKING

from pypsa_app.backend.services.runs.compute import ComputeError
from pypsa_app.backend.services.runs.record import TAIL_HEADER

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from pypsa_app.backend.services.runs.record import FailedJobLogs

logger = logging.getLogger(__name__)

TAIL_BYTES = 4096
MAX_LOG_FILES = 3
MAX_JOB_LOG_FILES = 2
ENRICH_BUDGET_SECONDS = 30.0

_TRACEBACK_MARKER = "Traceback (most recent call last):"
_EXCEPTION_LINE = re.compile(r"[A-Za-z_][\w.]*: \S")
_SLURM_KILL = re.compile(
    r"oom[-_ ]?kill|out of memory|due to time limit|cancelled at", re.IGNORECASE
)
# A frameless Snakemake error block: `WorkflowError:` alone on its line, the
# message on the next, or `WorkflowError: message` on one.
_ERROR_HEAD = re.compile(r"^([A-Za-z_][\w.]*(?:Error|Exception)):\s*(.*)$")


def cause_line(text: str) -> str | None:
    """The last exception line after the final traceback, else a slurm kill
    line, else the last frameless error block's head with its message."""
    lines = text.splitlines()
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].startswith(_TRACEBACK_MARKER):
            for line in reversed(lines[index + 1 :]):
                if _EXCEPTION_LINE.match(line):
                    return line.strip()
            break
    for line in reversed(lines):
        if _SLURM_KILL.search(line):
            return line.strip()
    for index in range(len(lines) - 1, -1, -1):
        head = _ERROR_HEAD.match(lines[index].strip())
        if head is None:
            continue
        name, message = head.groups()
        if not message:
            message = next(
                (line.strip() for line in lines[index + 1 :] if line.strip()), ""
            )
        return f"{name}: {message}" if message else f"{name}:"
    return None


def _capped(paths: list[str]) -> list[str]:
    """At most `MAX_LOG_FILES` paths, always keeping the last (the executor's log)."""
    if len(paths) <= MAX_LOG_FILES:
        return paths
    return [*paths[: MAX_LOG_FILES - 1], paths[-1]]


class _Tails:
    """The sections and cause one failed job's log tails yield, in read order."""

    def __init__(self, backend: ComputeBackend, workdir: str) -> None:
        self.backend = backend
        self.workdir = workdir
        self.sections: list[str] = []
        self.cause: str | None = None

    def read(self, path: str, label: str) -> None:
        tail = self.backend.read_workdir_tail(self.workdir, path, TAIL_BYTES)
        if tail is None:
            return
        self.sections.append(
            f"{TAIL_HEADER}{path} ({label}last {TAIL_BYTES} bytes) ==\n{tail}"
        )
        self.cause = self.cause or cause_line(tail)


def enrich_failed_jobs(
    backend: ComputeBackend, workdir: str, failures: Sequence[FailedJobLogs]
) -> None:
    """Fill `traceback` and prefix `error_message` per failed job, best-effort.

    The rule's own logs first; when they name no cause and a cluster ran the
    job, the scheduler's log for its id next. Stops once
    `ENRICH_BUDGET_SECONDS` have passed, so a slow cluster cannot stall the
    monitor tick; the skipped jobs keep their plain rows.
    """
    started = time.monotonic()

    def over_budget(failure: FailedJobLogs, skipped: int) -> bool:
        if time.monotonic() - started <= ENRICH_BUDGET_SECONDS:
            return False
        logger.warning(
            "failed job log enrichment over budget; skipping the rest",
            extra={"run_id": str(failure.job.run_id), "skipped": skipped},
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
        if over_budget(failure, len(failures) - position):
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
                if over_budget(failure, len(failures) - position):
                    out_of_time = True
                    break
                tails.read(path, label)
        except (ComputeError, OSError):
            logger.warning(
                "reading failed job logs failed; skipping enrichment",
                extra={"run_id": str(job.run_id)},
                exc_info=True,
            )
            return
        if tails.sections:
            job.traceback = "\n".join(tails.sections)
        if tails.cause:
            job.error_message = f"{tails.cause}\n{job.error_message}"
        if out_of_time:
            return
