"""Enrich failed job rows with the tail of the logs their rule wrote.

Snakemake's own `job_error` for a shell rule is the generic "see the log
files" line with no traceback. The monitor hands the jobs `apply_events`
flagged to `enrich_failed_jobs`, which reads the tail of each named log
through the compute backend (so a cluster mirror is read where it lives),
stores the sections in `RunJob.traceback` and lifts the cause line (a Python
exception or a slurm kill notice) onto the front of `error_message`.
"""

from __future__ import annotations

import logging
import posixpath
import re
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from pypsa_app.backend.services.runs.compute import ComputeError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from pypsa_app.backend.services.runs.record import FailedJobLogs

logger = logging.getLogger(__name__)

TAIL_BYTES = 4096
MAX_LOG_FILES = 3
TAIL_HEADER = "== tail of "

_TRACEBACK_MARKER = "Traceback (most recent call last):"
_EXCEPTION_LINE = re.compile(r"[A-Za-z_][\w.]*: \S")
_SLURM_KILL = re.compile(
    r"oom[-_ ]?kill|out of memory|due to time limit|cancelled at", re.IGNORECASE
)


def cause_line(text: str) -> str | None:
    """The line naming why a log's job died, or None.

    The last unindented `Name: message` line after the final traceback
    marker; else the last slurm-kill line (OOM, time limit, cancellation).
    """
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
    return None


def _root_relative(workdir: str, path: str) -> str | None:
    """`path` as the execution root sees it, or None when it cannot be told.

    A relative path is already root-relative. An absolute one is relative to
    the hub workdir when inside it, else to the cluster mirror, found as the
    `<workdir name>-<digest>` segment `slurm_ssh` mirrors the workdir into.
    """
    if not posixpath.isabs(path):
        return path
    try:
        return PurePosixPath(path).relative_to(workdir).as_posix()
    except ValueError:
        pass
    prefix = f"{PurePosixPath(workdir).name}-"
    parts = PurePosixPath(path).parts
    for index, part in enumerate(parts):
        if part.startswith(prefix) and index + 1 < len(parts):
            return PurePosixPath(*parts[index + 1 :]).as_posix()
    return None


def _capped(paths: list[str]) -> list[str]:
    """At most `MAX_LOG_FILES` paths: the first two plus the last, since the
    executor's own log is appended last."""
    if len(paths) <= MAX_LOG_FILES:
        return paths
    return [*paths[: MAX_LOG_FILES - 1], paths[-1]]


def enrich_failed_jobs(
    backend: ComputeBackend, workdir: str, failures: Sequence[FailedJobLogs]
) -> None:
    """Fill `traceback` and prefix `error_message` for each failed job.

    Best-effort: unreadable files are skipped, and a backend transport
    failure logs a warning and stops the batch, rows already written keeping
    their values. The caller commits.
    """
    for failure in failures:
        job = failure.job
        if job.traceback is not None or not failure.log_paths:
            continue
        sections: list[str] = []
        cause: str | None = None
        try:
            for raw in _capped(failure.log_paths):
                path = _root_relative(workdir, raw)
                if path is None:
                    continue
                tail = backend.read_workdir_tail(workdir, path, TAIL_BYTES)
                if tail is None:
                    continue
                sections.append(
                    f"{TAIL_HEADER}{path} (last {TAIL_BYTES} bytes) ==\n{tail}"
                )
                cause = cause or cause_line(tail)
        except ComputeError:
            logger.warning(
                "reading failed job logs failed; skipping enrichment",
                extra={"run_id": str(job.run_id)},
                exc_info=True,
            )
            return
        if sections:
            job.traceback = "\n".join(sections)
        if cause:
            job.error_message = f"{cause}\n{job.error_message}"
