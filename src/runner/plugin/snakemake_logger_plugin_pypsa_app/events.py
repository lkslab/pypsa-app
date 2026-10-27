"""The run telemetry's wire schema: one frozen dataclass per event kind.

Stdlib only, because the plugin deploys this file into the workflow's
environment next to its handler. The header's shape (`ts`, `event`,
`schema_version`) must never change, or a version mismatch would be skipped as
an invalid line instead of reported.
"""

from __future__ import annotations

import dataclasses
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

SCHEMA_VERSION = 1

# What `scheduler_job_id` can hold: a Slurm job id or an array task `N_M`.
EXTERNAL_JOBID = re.compile(r"[0-9]+(_[0-9]+)?")
EXTERNAL_JOBID_MAX = 64


def is_external_jobid(value: str) -> bool:
    return bool(EXTERNAL_JOBID.fullmatch(value)) and len(value) <= EXTERNAL_JOBID_MAX


@dataclass(frozen=True, kw_only=True)
class _Event:
    ts: datetime

    def __post_init__(self) -> None:
        if self.ts.tzinfo is None:
            msg = "ts must be timezone-aware"
            raise ValueError(msg)


@dataclass(frozen=True, kw_only=True)
class WorkflowStarted(_Event):
    event: Literal["workflow_started"] = "workflow_started"
    schema_version: int


@dataclass(frozen=True, kw_only=True)
class Rulegraph(_Event):
    event: Literal["rulegraph"] = "rulegraph"
    rulegraph: dict[str, Any] | None


@dataclass(frozen=True, kw_only=True)
class JobInfo(_Event):
    event: Literal["job_info"] = "job_info"
    jobid: int
    rule: str
    wildcards: dict[str, Any] | None
    resources: dict[str, Any] | None
    threads: int | None
    shellcmd: str | None
    log: list[str]
    benchmark: str | None
    reason: str | None
    # The job's file paths; one job's output being another's input is an edge.
    input: list[str]
    output: list[str]


@dataclass(frozen=True, kw_only=True)
class JobStarted(_Event):
    event: Literal["job_started"] = "job_started"
    jobs: list[int]


@dataclass(frozen=True, kw_only=True)
class JobFinished(_Event):
    event: Literal["job_finished"] = "job_finished"
    jobid: int
    cache: Literal["hit", "stored"] | None


@dataclass(frozen=True, kw_only=True)
class Section:
    kind: Literal["rule-log", "scheduler-log"]
    path: str
    size: int
    tail: str


@dataclass(frozen=True, kw_only=True)
class Sacct:
    state: str
    exit_code: str | None
    reason: str | None


@dataclass(frozen=True, kw_only=True)
class JobError(_Event):
    event: Literal["job_error"] = "job_error"
    jobid: int
    message: str
    exception: str | None
    traceback: str | None
    log: list[str]
    external_jobid: str | None
    sections: list[Section]
    sacct: Sacct | None

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.external_jobid is not None and not is_external_jobid(
            self.external_jobid
        ):
            msg = f"external_jobid {self.external_jobid!r} is not a scheduler job id"
            raise ValueError(msg)


@dataclass(frozen=True, kw_only=True)
class Progress(_Event):
    event: Literal["progress"] = "progress"
    done: int
    total: int


@dataclass(frozen=True, kw_only=True)
class Error(_Event):
    event: Literal["error"] = "error"
    message: str
    exception: str | None


@dataclass(frozen=True, kw_only=True)
class Benchmark(_Event):
    event: Literal["benchmark"] = "benchmark"
    jobid: int
    s: float | None
    max_rss: float | None
    cpu_time: float | None
    io_in: float | None
    io_out: float | None


EVENT_TYPES: tuple[type, ...] = (
    WorkflowStarted,
    Rulegraph,
    JobInfo,
    JobStarted,
    JobFinished,
    JobError,
    Progress,
    Error,
    Benchmark,
)


def serialize(event: Any) -> str:
    """One JSON line (no newline) for `event`."""
    return json.dumps(dataclasses.asdict(event), default=datetime.isoformat)
