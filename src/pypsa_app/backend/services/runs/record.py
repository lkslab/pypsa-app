"""Projects the backend's event stream onto ``run_jobs`` rows.

``apply_events`` is the one place that turns the JSONL events
``runner.events.parse_events`` returns into ``RunJob`` row mutations,
called by the run flow's monitor tick (``tasks/run_flow.py``) on every drain
of a run's events tail. Rows are keyed by ``(run_id, snakemake_job_id)`` and
every field write is a plain assignment, so replaying the same events twice
(the offset-based tail can re-deliver a chunk it already applied) leaves the
rows exactly as a single application would.

The rest of the module reads those rows back: ``job_rows`` and
``rule_aggregates`` back the jobs API route, ``failed_job_of`` backs
``RunResponse.failed_job`` (Task 5), each over the same ``Run.jobs``
relationship ``apply_events`` writes through.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from pypsa_app.backend.models import Run, RunJob, RunJobCache, RunJobStatus
from pypsa_app.backend.schemas.run import RuleAggregate, RunJobResponse, RunJobsResponse
from pypsa_app.backend.services.runs.cause import (
    VERDICT_HEADER,
    SchedulerVerdict,
    classify,
)

if TYPE_CHECKING:
    import uuid
    from collections.abc import Iterable, Sequence

    from sqlalchemy.orm import Session

    from runner.events import RunEvent

# A timestamp that never wins a "latest" comparison, for a job with no
# `finished_at` yet (should not happen for a FAILED job, but never raise
# over it).
_EPOCH = datetime(1970, 1, 1)  # noqa: DTZ001 naive, matching the TIMESTAMP columns

# Opens every section of a traceback built from rule log tails (`job_logs`).
TAIL_HEADER = "== tail of "

# Must match the plugin's `TAIL_BYTES`.
TAIL_BYTES = 4096

# Kept in step with the logger plugin's copy, which cannot import this module.
# Mirrors the plugin's external job id validation; fits `scheduler_job_id`.
_EXTERNAL_JOBID = re.compile(r"[0-9]+(_[0-9]+)?")
_EXTERNAL_JOBID_MAX = 64
_FRAME_LINE = re.compile(r'File "[^"]*", line \d+')
_ERROR_HEADER = re.compile(r'(\w+)(?: in rule \S+)?(?: in file "[^"]*", line \d+)?[:.]')

# Maps the plugin's lowercase wire values to the StrEnum members. Any other
# value, including a missing key, is left for the caller to leave untouched.
_CACHE_OUTCOMES = {"hit": RunJobCache.HIT, "stored": RunJobCache.STORED}


def _parse_ts(value: object) -> datetime | None:
    """ISO 8601 UTC (as the plugin writes it) -> naive UTC datetime.

    None for anything not a well-formed timestamp string, so a malformed or
    missing ``ts`` degrades to "unknown time" rather than raising.
    """
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def _opt_str(value: object) -> str | None:
    return None if value is None else str(value)


def _opt_text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _first_log_path(value: object) -> str | None:
    if isinstance(value, list) and value:
        first = value[0]
        return first if isinstance(first, str) else None
    return None


def _log_paths(value: object) -> list[str]:
    """The string entries of an event's `log` list, deduped, order kept."""
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(entry for entry in value if isinstance(entry, str)))


def _external_jobid(value: object) -> str | None:
    """The scheduler's own id for the job, from the event's `aux` data.

    A remote executor (slurm, cluster-generic) puts it there as
    `external_jobid`; a local run has none.
    """
    if not isinstance(value, dict):
        return None
    jobid = value.get("external_jobid")
    if isinstance(jobid, bool) or not isinstance(jobid, str | int):
        return None
    return str(jobid) or None


@dataclass(frozen=True)
class FailedJobLogs:
    """A failed job with no traceback or plugin evidence and the log paths its
    event named.

    `external_jobid` is the scheduler's id when a cluster ran the job, the
    key to its own log file (`ComputeBackend.find_job_logs`).
    """

    job: RunJob
    log_paths: list[str]
    external_jobid: str | None = None


class _EventProjector:
    """One `apply_events` call's worth of state: the job-row cache, and which
    jobs a `benchmark` event has already refined this batch (see
    `_apply_job_finished`).
    """

    def __init__(self, db: Session, run: Run) -> None:
        self._db = db
        self._run = run
        self._rows: dict[int, RunJob] = {
            job.snakemake_job_id: job
            for job in db.scalars(select(RunJob).where(RunJob.run_id == run.id))
        }
        self._benchmarked: set[int] = set()
        self._failed: dict[int, FailedJobLogs] = {}

    def apply(self, events: Iterable[RunEvent]) -> list[FailedJobLogs]:
        handlers = {
            "rulegraph": self._apply_rulegraph,
            "progress": self._apply_progress,
            "job_info": self._apply_job_info,
            "job_started": self._apply_job_started,
            "job_finished": self._apply_job_finished,
            "job_error": self._apply_job_error,
            "benchmark": self._apply_benchmark,
            "error": self._apply_error,
        }
        for event in events:
            name = event.get("event")
            handler = handlers.get(name) if isinstance(name, str) else None
            if handler is not None:
                handler(event)
        return list(self._failed.values())

    def _row(self, jobid: int) -> RunJob:
        row = self._rows.get(jobid)
        if row is None:
            row = RunJob(run_id=self._run.id, snakemake_job_id=jobid, rule="")
            self._db.add(row)
            self._rows[jobid] = row
        return row

    def _apply_rulegraph(self, event: RunEvent) -> None:
        self._run.rulegraph = event.get("rulegraph")

    def _apply_progress(self, event: RunEvent) -> None:
        self._run.jobs_finished = event.get("done")
        self._run.total_job_count = event.get("total")

    def _apply_job_info(self, event: RunEvent) -> None:
        jobid = event.get("jobid")
        if not isinstance(jobid, int):
            return
        row = self._row(jobid)
        row.rule = event.get("rule") or ""
        row.wildcards = event.get("wildcards")
        row.resources = event.get("resources")
        row.threads = event.get("threads")
        row.shellcmd = event.get("shellcmd")
        row.log_path = _first_log_path(event.get("log"))
        row.benchmark_path = event.get("benchmark")
        reason = event.get("reason")
        row.reason = (
            reason if reason is None or isinstance(reason, str) else str(reason)
        )

    def _apply_job_started(self, event: RunEvent) -> None:
        ts = _parse_ts(event.get("ts"))
        for jobid in event.get("jobs") or []:
            if not isinstance(jobid, int):
                continue
            row = self._row(jobid)
            row.status = RunJobStatus.RUNNING
            row.started_at = ts

    def _apply_job_finished(self, event: RunEvent) -> None:
        jobid = event.get("jobid")
        if not isinstance(jobid, int):
            return
        ts = _parse_ts(event.get("ts"))
        row = self._row(jobid)
        row.status = RunJobStatus.COMPLETED
        row.finished_at = ts
        cache_value = event.get("cache")
        cache = (
            _CACHE_OUTCOMES.get(cache_value) if isinstance(cache_value, str) else None
        )
        if cache is not None:
            row.cache = cache
        # Only computed from the started/finished delta when a `benchmark`
        # for this job has not already set a more precise value, this batch
        # or an earlier one (the plugin always emits `benchmark`, when it
        # emits one at all, right after `job_finished` for the same job, but
        # never trust that ordering over what has actually been seen, and a
        # replayed `job_finished` must not clobber a benchmark applied in a
        # prior `apply_events` call).
        if (
            jobid not in self._benchmarked
            and row.wall_seconds is None
            and row.started_at is not None
            and ts
        ):
            row.wall_seconds = (ts - row.started_at).total_seconds()

    def _apply_job_error(self, event: RunEvent) -> None:
        jobid = event.get("jobid")
        if not isinstance(jobid, int):
            return
        row = self._row(jobid)
        row.status = RunJobStatus.FAILED
        row.finished_at = _parse_ts(event.get("ts"))
        evidence = event.get("evidence")
        if isinstance(evidence, dict):
            self._apply_evidence(row, event, evidence)
            return
        if not event.get("traceback") and (row.traceback or "").startswith(TAIL_HEADER):
            # A replayed drain: the row already carries its log-tail enrichment.
            self._failed.pop(jobid, None)
            return
        message = event.get("message")
        exception = event.get("exception")
        row.error_message = f"{exception}\n{message}" if exception else message
        row.traceback = event.get("traceback")
        # The last event per job decides, so a later traceback drops the entry.
        if row.traceback:
            self._failed.pop(jobid, None)
        else:
            paths = _log_paths(event.get("log"))
            if not paths and row.log_path:
                paths = [row.log_path]
            self._failed[jobid] = FailedJobLogs(
                job=row,
                log_paths=paths,
                external_jobid=_external_jobid(event.get("aux")),
            )

    def _apply_evidence(
        self, row: RunJob, event: RunEvent, evidence: dict[str, Any]
    ) -> None:
        """Project a plugin-gathered `evidence` payload onto the failed row.

        The job never enters `self._failed`: the plugin already read the logs.
        """
        external = event.get("external_jobid")
        row.scheduler_job_id = (
            external
            if isinstance(external, str)
            and len(external) <= _EXTERNAL_JOBID_MAX
            and _EXTERNAL_JOBID.fullmatch(external)
            else None
        )
        raw_sections = evidence.get("sections")
        sections = [
            section
            for section in (raw_sections if isinstance(raw_sections, list) else [])
            if isinstance(section, dict) and isinstance(section.get("tail"), str)
        ]
        signals = evidence.get("signals")
        sacct = signals.get("sacct") if isinstance(signals, dict) else None
        verdict = (
            SchedulerVerdict(
                job_id=row.scheduler_job_id or "",
                state=str(sacct.get("state") or ""),
                exit_code=_opt_str(sacct.get("exit_code")),
                reason=_opt_str(sacct.get("reason")),
            )
            if isinstance(sacct, dict)
            else None
        )
        traceback = _opt_text(event.get("traceback"))
        exception = _opt_text(event.get("exception"))
        parts: list[str] = []
        if traceback:
            parts.append(traceback)
        for section in sections:
            label = (
                f"scheduler job {row.scheduler_job_id}, "
                if section.get("kind") == "scheduler-log"
                else ""
            )
            parts.append(
                f"{TAIL_HEADER}{section.get('path')} "
                f"({label}last {TAIL_BYTES} bytes) ==\n{section['tail']}"
            )
        if verdict is not None:
            parts.append(
                f"{VERDICT_HEADER}(sacct job {verdict.job_id}) ==\n"
                f"State: {verdict.state}\n"
                f"ExitCode: {verdict.exit_code}\n"
                f"Reason: {verdict.reason}"
            )
        result = classify(
            exception=exception,
            traceback=traceback,
            tails=[section["tail"] for section in sections],
            verdict=verdict,
        )
        message = event.get("message")
        head = exception or result.cause
        row.traceback = "\n".join(parts) if parts else None
        row.cause = result.cause
        row.cause_class = result.cause_class
        row.error_message = f"{head}\n{message}" if head else message
        self._failed.pop(row.snakemake_job_id, None)

    def _apply_benchmark(self, event: RunEvent) -> None:
        jobid = event.get("jobid")
        if not isinstance(jobid, int):
            return
        row = self._row(jobid)
        row.wall_seconds = event.get("s")
        row.max_rss_mb = event.get("max_rss")
        row.cpu_seconds = event.get("cpu_time")
        row.io_in_mb = event.get("io_in")
        row.io_out_mb = event.get("io_out")
        self._benchmarked.add(jobid)

    def _apply_error(self, event: RunEvent) -> None:
        # First wins, so a later error event or a replayed drain keeps the
        # first failure's line.
        if self._run.error is None:
            self._run.error = (
                exception_line(event.get("message")) or event.get("exception") or None
            )


def apply_events(
    db: Session, run: Run, events: Iterable[RunEvent]
) -> list[FailedJobLogs]:
    """Fold a batch of run events into `run`'s job rows and progress fields.

    Mutates rows reached through a direct query (not `run.jobs`, which may
    already be loaded and stale) and the caller commits. A job id a row does
    not exist for yet is created on the spot (rule ``""`` until a `job_info`
    for it arrives), so `job_started` racing ahead of `job_info` never loses
    events.

    Returns the jobs that failed without a traceback or plugin evidence, with
    the log paths their last `job_error` named (the row's `log_path` when
    none), for enrichment.
    """
    return _EventProjector(db, run).apply(events)


def exception_line(text: str | None) -> str | None:
    """The `Class: message` line of a Snakemake-logged error, or None."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if not lines:
        return None
    first = lines[0]
    if first.startswith("Traceback"):
        return lines[-1]
    # `format_error` shape: `Class[ in rule R][ in file "F", line N]:`, the
    # message, then frame lines, so the last line is a frame, not the cause.
    header = _ERROR_HEADER.fullmatch(first)
    if header is None:
        return first
    name = header.group(1)
    # A wrapper header (`RuleException:`) over the cause's own header.
    if first.endswith(":") and len(lines) > 1 and _ERROR_HEADER.fullmatch(lines[1]):
        return exception_line("\n".join(lines[1:]))
    if first.endswith(":") and len(lines) > 1 and not _FRAME_LINE.match(lines[1]):
        return f"{name}: {lines[1]}"
    return name


def failed_jobs_of(run: Run) -> list[RunJob]:
    """The run's failed jobs, earliest first by `finished_at`, then by job id."""
    failed = [job for job in run.jobs if job.status == RunJobStatus.FAILED]
    return sorted(
        failed, key=lambda job: (job.finished_at or _EPOCH, job.snakemake_job_id)
    )


def failed_job_of(run: Run) -> RunJob | None:
    """The run's earliest failed job, the head of `failed_jobs_of`."""
    failed = failed_jobs_of(run)
    return failed[0] if failed else None


def job_rows(db: Session, run_id: uuid.UUID) -> list[RunJob]:
    """Every job row for a run, in the same order as `Run.jobs`."""
    stmt = (
        select(RunJob).where(RunJob.run_id == run_id).order_by(RunJob.snakemake_job_id)
    )
    return list(db.scalars(stmt))


def rule_aggregates(jobs: Sequence[RunJob]) -> list[RuleAggregate]:
    """Per-rule roll-up over a run's job rows, in first-seen rule order."""
    by_rule: dict[str, list[RunJob]] = {}
    for job in jobs:
        by_rule.setdefault(job.rule, []).append(job)

    aggregates: list[RuleAggregate] = []
    for rule, rule_jobs in by_rule.items():
        wall = [job.wall_seconds for job in rule_jobs if job.wall_seconds is not None]
        rss = [job.max_rss_mb for job in rule_jobs if job.max_rss_mb is not None]
        cpu = [job.cpu_seconds for job in rule_jobs if job.cpu_seconds is not None]
        mem_requested = [
            job.resources["mem_mb"]
            for job in rule_jobs
            if isinstance(job.resources, dict)
            and isinstance(job.resources.get("mem_mb"), (int, float))
        ]
        aggregates.append(
            RuleAggregate(
                rule=rule,
                jobs=len(rule_jobs),
                completed=sum(
                    1 for job in rule_jobs if job.status == RunJobStatus.COMPLETED
                ),
                failed=sum(1 for job in rule_jobs if job.status == RunJobStatus.FAILED),
                wall_max_seconds=max(wall) if wall else None,
                wall_total_seconds=sum(wall) if wall else None,
                peak_rss_mb=max(rss) if rss else None,
                cpu_seconds=sum(cpu) if cpu else None,
                mem_mb_requested_max=max(mem_requested) if mem_requested else None,
                cached=sum(1 for job in rule_jobs if job.cache == RunJobCache.HIT),
            )
        )
    return aggregates


def jobs_response(db: Session, run: Run) -> RunJobsResponse:
    """The `GET /runs/{run_id}/jobs` payload: rows, per-rule aggregates, DAG."""
    jobs = job_rows(db, run.id)
    return RunJobsResponse(
        jobs=[RunJobResponse.model_validate(job) for job in jobs],
        rules=rule_aggregates(jobs),
        rulegraph=run.rulegraph,
    )


__all__ = [
    "FailedJobLogs",
    "apply_events",
    "exception_line",
    "failed_job_of",
    "failed_jobs_of",
    "job_rows",
    "jobs_response",
    "rule_aggregates",
]
