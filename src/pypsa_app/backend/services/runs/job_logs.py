"""Enrich failed job rows with the tail of the logs their rule wrote.

Reads the tails through the compute backend, stores them in `RunJob.traceback`
and prefixes the cause line onto `error_message`.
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
    """The last exception line after the final traceback, else a slurm kill line."""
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
    """`path` relative to the execution root, finding a mirror by its digest."""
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
    """At most `MAX_LOG_FILES` paths, always keeping the last (the executor's log)."""
    if len(paths) <= MAX_LOG_FILES:
        return paths
    return [*paths[: MAX_LOG_FILES - 1], paths[-1]]


def enrich_failed_jobs(
    backend: ComputeBackend, workdir: str, failures: Sequence[FailedJobLogs]
) -> None:
    """Fill `traceback` and prefix `error_message` per failed job, best-effort."""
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
