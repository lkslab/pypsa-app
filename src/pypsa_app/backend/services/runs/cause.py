"""Cause extraction and classification for a failed job.

`cause_line` picks the one line that names the failure out of log text;
`classify` files a failure under a `RunJobCauseClass` from the exception, the
traceback and log tails, and the scheduler's verdict.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pypsa_app.backend.models import RunJobCauseClass

if TYPE_CHECKING:
    from collections.abc import Sequence

# Opens the `sacct` section of `RunJob.traceback`.
VERDICT_HEADER = "== scheduler verdict "

DATA_HOSTS: tuple[str, ...] = (
    "zenodo.org",
    "github.com",
    "githubusercontent.com",
    "copernicus.eu",
    "ecmwf.int",
    "europa.eu",
    "entsoe.eu",
    "naturalearthdata.com",
    "worldbank.org",
    "openstreetmap.org",
    "overpass-api.de",
    "geofabrik.de",
    "gebco.net",
    "nrel.gov",
    "irena.org",
)

_TRACEBACK_MARKER = "Traceback (most recent call last):"
_EXCEPTION_LINE = re.compile(r"[A-Za-z_][\w.]*: \S")
_FRAMELESS_HEAD = re.compile(r"([A-Za-z_][\w.]*(?:Error|Exception)):\s*(.*)")
_SLURM_KILL_LINE = re.compile(
    r"oom[-_ ]?kill|out of memory|due to time limit|cancelled at", re.IGNORECASE
)
_SLURM_KILL = re.compile(
    r"oom[-_ ]?kill|out of memory|due to time limit|cancelled at .* due to",
    re.IGNORECASE,
)
_TRANSIENT_STATUS = re.compile(
    r"\b5\d\d\b|Server Error|Bad Gateway|Gateway Time-?out|Service Unavailable"
    r"|Max retries exceeded|Connection reset by peer|Read timed out"
    r"|Temporary failure in name resolution",
)
_SOLVER = re.compile(
    r"Optimization failed|termination condition|infeasible|unbounded|GurobiError"
    r"|Solver status|solver .* not (found|available)",
    re.IGNORECASE,
)
_INFRA = re.compile(
    r"slurmstepd: error:|srun: error:|sbatch: error:|Lmod has detected"
    r"|module: command not found|Unable to locate a modulefile"
)
_KILL_STATES = {"OUT_OF_MEMORY", "TIMEOUT"}
_INFRA_STATES = {
    "NODE_FAIL",
    "BOOT_FAIL",
    "PREEMPTED",
    "DEADLINE",
    "REVOKED",
    "CANCELLED",
}


@dataclass(frozen=True)
class SchedulerVerdict:
    """The scheduler's own account of how a job ended."""

    job_id: str
    state: str
    exit_code: str | None
    reason: str | None


@dataclass(frozen=True)
class Classification:
    cause: str | None
    cause_class: RunJobCauseClass


def _frameless_cause(lines: list[str]) -> str | None:
    """The last `XError:` block head, its message inline or on the next line."""
    for index in range(len(lines) - 1, -1, -1):
        head = _FRAMELESS_HEAD.fullmatch(lines[index].strip())
        if head is None:
            continue
        message = head.group(2).strip()
        if not message:
            message = next(
                (line.strip() for line in lines[index + 1 :] if line.strip()), ""
            )
        if message:
            return f"{head.group(1)}: {message}"
    return None


def cause_line(text: str) -> str | None:
    """The last exception line after the final traceback, else a slurm kill
    line, else the last frameless `XError:` block."""
    lines = text.splitlines()
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].startswith(_TRACEBACK_MARKER):
            for line in reversed(lines[index + 1 :]):
                if _EXCEPTION_LINE.match(line):
                    return line.strip()
            break
    for line in reversed(lines):
        if _SLURM_KILL_LINE.search(line):
            return line.strip()
    return _frameless_cause(lines)


def _state(verdict: SchedulerVerdict | None) -> str:
    if verdict is None:
        return ""
    return re.split(r"[ +]", verdict.state.strip().upper(), maxsplit=1)[0]


def _external_transient(texts: Sequence[str]) -> bool:
    return any(
        any(host in line for host in DATA_HOSTS) and _TRANSIENT_STATUS.search(line)
        for text in texts
        for line in text.splitlines()
    )


def _cause_class(
    texts: Sequence[str], state: str, cause_lines: Sequence[str]
) -> RunJobCauseClass:
    if state in _KILL_STATES or any(_SLURM_KILL.search(t) for t in texts):
        return RunJobCauseClass.RESOURCE_KILL
    if state in _INFRA_STATES:
        return RunJobCauseClass.SCHEDULER_INFRA
    if _external_transient(cause_lines or texts):
        return RunJobCauseClass.EXTERNAL_TRANSIENT
    if any(_SOLVER.search(t) for t in texts):
        return RunJobCauseClass.SOLVER
    if any(_INFRA.search(t) for t in texts):
        return RunJobCauseClass.SCHEDULER_INFRA
    return RunJobCauseClass.UNKNOWN


def classify(
    *,
    exception: str | None,
    traceback: str | None,
    tails: Sequence[str],
    verdict: SchedulerVerdict | None,
) -> Classification:
    """The cause line and class of one failed job."""
    cause = exception or next(
        (line for tail in tails if (line := cause_line(tail))), None
    )
    if not cause and verdict is not None:
        cause = f"Slurm job {verdict.job_id} ended {verdict.state}"
        if verdict.exit_code:
            cause += f" (exit code {verdict.exit_code})"
    texts = [traceback or "", *tails]
    # A wrapper exception hides the real error in a rule-log tail, so rule 4
    # looks at every cause line, never retry warnings.
    sacct = f"Slurm job {verdict.job_id} ended {verdict.state}" if verdict else None
    cause_lines = [
        line for line in (exception, *(cause_line(t) for t in tails), sacct) if line
    ]
    return Classification(
        cause or None, _cause_class(texts, _state(verdict), cause_lines)
    )
