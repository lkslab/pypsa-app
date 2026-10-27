"""Typed run events for tests: build dataclasses, never hand-written dicts."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from runner.events import (
    SCHEMA_VERSION,
    Benchmark,
    Error,
    JobFinished,
    JobInfo,
    JobStarted,
    Progress,
    WorkflowStarted,
    serialize,
)

if TYPE_CHECKING:
    from runner.events import RunEvent

TS = datetime(2025, 1, 1, 10, 0, tzinfo=UTC)


def jsonl(*events: RunEvent) -> str:
    """The events as the plugin writes them, one line each."""
    return "".join(serialize(event) + "\n" for event in events)


def workflow_started(version: int = SCHEMA_VERSION) -> WorkflowStarted:
    return WorkflowStarted(ts=TS, schema_version=version)


def job_info(jobid: int, rule: str = "solve", **fields: Any) -> JobInfo:
    defaults: dict[str, Any] = {
        "wildcards": None,
        "resources": None,
        "threads": None,
        "shellcmd": None,
        "log": [],
        "benchmark": None,
        "reason": None,
        "input": [],
        "output": [],
    }
    return JobInfo(ts=TS, jobid=jobid, rule=rule, **{**defaults, **fields})


def job_started(*jobids: int, ts: datetime = TS) -> JobStarted:
    return JobStarted(ts=ts, jobs=list(jobids))


def job_finished(
    jobid: int, cache: Literal["hit", "stored"] | None = None, ts: datetime = TS
) -> JobFinished:
    return JobFinished(ts=ts, jobid=jobid, cache=cache)


def progress(done: int, total: int) -> Progress:
    return Progress(ts=TS, done=done, total=total)


def benchmark(jobid: int, **metrics: float | None) -> Benchmark:
    defaults: dict[str, float | None] = {
        "s": None,
        "max_rss": None,
        "cpu_time": None,
        "io_in": None,
        "io_out": None,
    }
    return Benchmark(ts=TS, jobid=jobid, **{**defaults, **metrics})


def error(message: str, exception: str | None = None) -> Error:
    return Error(ts=TS, message=message, exception=exception)
