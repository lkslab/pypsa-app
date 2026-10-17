"""Summarises a failed run's jobs for the assistant.

``failed_jobs_block`` renders the ``Failed jobs:`` block the run-finished
monitor event leads with: one line per distinct exception, the innermost
traceback frame beside it, and the tail of a job's ``log:`` file when the job
raised no in-process exception. ``status_failed_jobs`` is the capped
drill-down list the agent run-status route returns.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import resolve_workdir_file
from pypsa_app.backend.models import RunJobCauseClass
from pypsa_app.backend.schemas.run import RunJobFailure
from pypsa_app.backend.services.runs.cause import VERDICT_HEADER, cause_line
from pypsa_app.backend.services.runs.record import (
    TAIL_HEADER,
    exception_line,
    failed_jobs_of,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pypsa_app.backend.models import Project, Run, RunJob

logger = logging.getLogger(__name__)

BLOCK_MAX_LINES = 5
LOG_TAIL_LINES = 10
LOG_TAIL_MAX_CHARS = 1500
# Read at most this much from the end of a job log, enough for the tail.
_LOG_READ_WINDOW = LOG_TAIL_MAX_CHARS * 8
STATUS_MAX_JOBS = 20
# Above the largest evidence traceback: python traceback, 4 tails of 4096 bytes
# with headers, and the scheduler verdict.
STATUS_TRACEBACK_MAX_CHARS = 24000

# Matches traceback frames and `format_error`'s ` in file "F", line N` header,
# so a Snakefile error without frames still points at its line.
_FRAME = re.compile(r'[Ff]ile "([^"]+)", line (\d+)')


def innermost_frame(traceback: str) -> str | None:
    """``file:line`` of a traceback's last frame, or None when none parses."""
    frames = _FRAME.findall(traceback)
    if not frames:
        return None
    file, line = frames[-1]
    return f"{file}:{line}"


def failure_line(job: RunJob) -> str | None:
    """The line naming why ``job`` failed, None when nothing explains it."""
    if job.cause:
        return job.cause
    traceback = job.traceback
    if traceback is None:
        return None
    if traceback.startswith(TAIL_HEADER):
        return cause_line(traceback)
    return exception_line(traceback)


def _job_label(job: RunJob) -> str:
    wildcards = job.wildcards or {}
    label = job.rule
    if wildcards:
        label += "[" + ",".join(f"{k}={v}" for k, v in wildcards.items()) + "]"
    return f"{label} (jobid {job.snakemake_job_id})"


def _log_tail(project: Project, job: RunJob) -> str | None:
    """The last lines of a job's ``log:`` file, None when it can't be read."""
    if not job.log_path:
        return None
    try:
        path = resolve_workdir_file(project, job.log_path)
        with path.open("rb") as handle:
            handle.seek(max(0, path.stat().st_size - _LOG_READ_WINDOW))
            text = handle.read().decode("utf-8", errors="replace")
    except (DomainError, OSError):
        logger.debug("No log tail for job %s", job.id, exc_info=True)
        return None
    return _last_lines(text)


def _last_lines(text: str) -> str | None:
    tail = "\n".join(text.splitlines()[-LOG_TAIL_LINES:])[-LOG_TAIL_MAX_CHARS:]
    return tail.strip() or None


def _unexplained_entry(project: Project, job: RunJob) -> str:
    text = f"{_job_label(job)}: no exception captured"
    traceback = job.traceback or ""
    if traceback.startswith((TAIL_HEADER, VERDICT_HEADER)):
        stored = _last_lines(traceback)
        if stored is not None:
            rows = "\n".join(f"    {row}" for row in stored.splitlines())
            return f"{text}\n  stored evidence:\n{rows}"
    tail = _log_tail(project, job)
    if tail is not None:
        rows = "\n".join(f"    {row}" for row in tail.splitlines())
        text += f"\n  tail of {job.log_path}:\n{rows}"
    return text


def _group_entry(jobs: list[RunJob]) -> str:
    head = jobs[0]
    traceback = head.traceback or ""
    cause_class = head.cause_class
    tag = (
        f" [{cause_class}]"
        if cause_class is not None and cause_class != RunJobCauseClass.UNKNOWN
        else ""
    )
    text = f"{_job_label(head)}{tag}: {failure_line(head)}"
    frame = innermost_frame(traceback)
    if frame is not None:
        text += f" @ {frame}"
    if len(jobs) > 1:
        text += f" ({len(jobs)} jobs: {', '.join(job.rule for job in jobs)})"
    return text


def _entries(jobs: Sequence[RunJob]) -> list[list[RunJob]]:
    """``jobs`` in first-failed order, those sharing an exception line grouped."""
    groups: dict[str, list[RunJob]] = {}
    entries: list[list[RunJob]] = []
    for job in jobs:
        line = failure_line(job)
        if line is None:
            entries.append([job])
        elif line in groups:
            groups[line].append(job)
        else:
            groups[line] = [job]
            entries.append(groups[line])
    return entries


def failed_jobs_block(project: Project, jobs: Sequence[RunJob]) -> str | None:
    """The ``Failed jobs:`` block for ``jobs``, None when there are none."""
    entries = _entries(jobs)
    if not entries:
        return None
    lines = ["Failed jobs:"]
    for entry in entries[:BLOCK_MAX_LINES]:
        text = (
            _group_entry(entry)
            if failure_line(entry[0]) is not None
            else _unexplained_entry(project, entry[0])
        )
        lines.append(f"- {text}")
    hidden = sum(len(entry) for entry in entries[BLOCK_MAX_LINES:])
    if hidden:
        lines.append(f"+{hidden} more failed jobs")
    return "\n".join(lines)


def status_failed_jobs(run: Run) -> list[RunJobFailure]:
    """Every failed job, earliest first, capped in count and traceback size."""
    failures: list[RunJobFailure] = []
    for job in failed_jobs_of(run)[:STATUS_MAX_JOBS]:
        failure = RunJobFailure.model_validate(job)
        if failure.traceback is not None:
            failure.traceback = failure.traceback[-STATUS_TRACEBACK_MAX_CHARS:]
        failures.append(failure)
    return failures
