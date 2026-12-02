"""Projects the backend's event stream onto ``run_jobs`` rows.

``apply_events`` turns the JSONL events ``runner.events.parse_events`` returns into
``RunJob`` row mutations on every drain of a run's events tail. Every field write is a
plain assignment, so replaying a chunk the offset-based tail re-delivered leaves the
rows as a single application would.

The rest of the module reads those rows back, ``job_rows`` and ``rule_aggregates`` for
the jobs API route and ``earliest_failed_job`` for ``RunResponse.failed_job``.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.models import Run, RunJob, RunJobCache, RunJobStatus
from pypsa_app.backend.schemas.run import (
    JobEdge,
    RuleAggregate,
    RunJobResponse,
    RunJobsResponse,
)
from pypsa_app.backend.services.runs.cause import SchedulerVerdict
from pypsa_app.backend.services.runs.evidence import (
    decide_failure,
    render_tail,
    render_verdict,
    starts_with_tail,
    write_failure,
)
from runner.events import (
    SCHEMA_VERSION,
    Benchmark,
    Error,
    JobError,
    JobFinished,
    JobInfo,
    JobStarted,
    Progress,
    Rulegraph,
    WorkflowStarted,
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

# A failed attempt writes these fields; a Snakemake retry clears them.
_ATTEMPT_FIELDS = (
    "error_message",
    "traceback",
    "cause",
    "cause_class",
    "finished_at",
    "scheduler_job_id",
)

# Maps the plugin's lowercase wire values to the StrEnum members.
_CACHE_OUTCOMES = {"hit": RunJobCache.HIT, "stored": RunJobCache.STORED}


def _naive(ts: datetime) -> datetime:
    """An aware timestamp as naive UTC, for the TIMESTAMP columns."""
    return ts.astimezone(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class FailedJobLogs:
    """A failed job with no traceback or plugin evidence and the log paths its
    event named, with the event's exception and bare message."""

    job: RunJob
    log_paths: list[str]
    exception: str | None
    message: str


@dataclass(frozen=True)
class Applied:
    """What `apply_events` leaves for its caller."""

    failures: list[FailedJobLogs]
    # A header version other than `SCHEMA_VERSION`, which leaves the batch unapplied.
    schema_mismatch: int | None = None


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
        # When each stored FAILED row last failed, so a replayed start between
        # earlier attempts never clears the evidence of the final one.
        self._stored_failures: dict[int, datetime] = {
            jobid: row.finished_at
            for jobid, row in self._rows.items()
            if row.status == RunJobStatus.FAILED and row.finished_at is not None
        }

    def apply(self, events: Iterable[RunEvent]) -> Applied:
        for event in events:
            match event:
                case WorkflowStarted():
                    if event.schema_version != SCHEMA_VERSION:
                        return Applied(
                            list(self._failed.values()), event.schema_version
                        )
                case Rulegraph():
                    self._apply_rulegraph(event)
                case Progress():
                    self._apply_progress(event)
                case JobInfo():
                    self._apply_job_info(event)
                case JobStarted():
                    self._apply_job_started(event)
                case JobFinished():
                    self._apply_job_finished(event)
                case JobError():
                    self._apply_job_error(event)
                case Benchmark():
                    self._apply_benchmark(event)
                case Error():
                    self._apply_error(event)
        return Applied(list(self._failed.values()))

    def _row(self, jobid: int) -> RunJob:
        if jobid not in self._rows:
            row = RunJob(run_id=self._run.id, snakemake_job_id=jobid, rule="")
            self._db.add(row)
            self._rows[jobid] = row
        return self._rows[jobid]

    def _apply_rulegraph(self, event: Rulegraph) -> None:
        self._run.rulegraph = event.rulegraph

    def _apply_progress(self, event: Progress) -> None:
        self._run.jobs_finished = event.done
        self._run.total_job_count = event.total

    def _apply_job_info(self, event: JobInfo) -> None:
        row = self._row(event.jobid)
        row.rule = event.rule
        row.wildcards = event.wildcards
        row.resources = event.resources
        row.threads = event.threads
        row.shellcmd = event.shellcmd
        row.inputs = event.input
        row.outputs = event.output
        row.log_path = event.log[0] if event.log else None
        row.benchmark_path = event.benchmark
        row.reason = event.reason

    def _apply_job_started(self, event: JobStarted) -> None:
        ts = _naive(event.ts)
        for jobid in event.jobs:
            row = self._row(jobid)
            # A FAILED row starting after its failure is a Snakemake retry under
            # the same job id; a replayed start precedes the failure it led to.
            if (
                row.status == RunJobStatus.FAILED
                and row.finished_at is not None
                and ts > self._stored_failures.get(jobid, row.finished_at)
                and ts > row.finished_at
            ):
                for field in _ATTEMPT_FIELDS:
                    setattr(row, field, None)
                self._failed.pop(jobid, None)
            row.status = RunJobStatus.RUNNING
            row.started_at = ts

    def _apply_job_finished(self, event: JobFinished) -> None:
        ts = _naive(event.ts)
        row = self._row(event.jobid)
        row.status = RunJobStatus.COMPLETED
        row.finished_at = ts
        if event.cache is not None:
            row.cache = _CACHE_OUTCOMES[event.cache]
        # Only computed from the started/finished delta when a `benchmark`
        # for this job has not already set a more precise value, this batch
        # or an earlier one (the plugin always emits `benchmark`, when it
        # emits one at all, right after `job_finished` for the same job, but
        # never trust that ordering over what has actually been seen, and a
        # replayed `job_finished` must not clobber a benchmark applied in a
        # prior `apply_events` call).
        if (
            event.jobid not in self._benchmarked
            and row.wall_seconds is None
            and row.started_at is not None
        ):
            row.wall_seconds = (ts - row.started_at).total_seconds()

    def _apply_job_error(self, event: JobError) -> None:
        row = self._row(event.jobid)
        row.status = RunJobStatus.FAILED
        row.finished_at = _naive(event.ts)
        row.scheduler_job_id = event.external_jobid
        if event.traceback or event.sections or event.sacct is not None:
            self._apply_evidence(row, event)
            return
        if starts_with_tail(row.traceback):
            # A replayed drain: the row already carries its log-tail enrichment.
            self._failed.pop(event.jobid, None)
            return
        write_failure(
            row,
            decide_failure(
                exception=event.exception,
                message=event.message,
                parts=[],
                traceback=None,
                tails=[],
                verdict=None,
            ),
        )
        paths = list(dict.fromkeys(event.log))
        if not paths and row.log_path:
            paths = [row.log_path]
        self._failed[event.jobid] = FailedJobLogs(
            job=row,
            log_paths=paths,
            exception=event.exception,
            message=event.message,
        )

    def _apply_evidence(self, row: RunJob, event: JobError) -> None:
        """Project a failed job's traceback, log tails and scheduler verdict.

        The job never enters `self._failed`: the plugin already read the logs.
        """
        verdict = (
            SchedulerVerdict(
                job_id=event.external_jobid or "",
                state=event.sacct.state,
                exit_code=event.sacct.exit_code,
                reason=event.sacct.reason,
            )
            if event.sacct is not None
            else None
        )
        parts: list[str] = []
        if event.traceback:
            parts.append(event.traceback)
        parts.extend(
            render_tail(
                section.path,
                section.tail,
                budget=len(section.tail.encode()),
                size=section.size,
                scheduler_log=section.kind == "scheduler-log",
                scheduler_job_id=event.external_jobid,
            )
            for section in event.sections
        )
        if verdict is not None:
            parts.append(render_verdict(verdict))
        write_failure(
            row,
            decide_failure(
                exception=event.exception,
                message=event.message,
                parts=parts,
                traceback=event.traceback,
                tails=[section.tail for section in event.sections],
                verdict=verdict,
            ),
        )
        self._failed.pop(row.snakemake_job_id, None)

    def _apply_benchmark(self, event: Benchmark) -> None:
        row = self._row(event.jobid)
        row.wall_seconds = event.s
        row.max_rss_mb = event.max_rss
        row.cpu_seconds = event.cpu_time
        row.io_in_mb = event.io_in
        row.io_out_mb = event.io_out
        self._benchmarked.add(event.jobid)

    def _apply_error(self, event: Error) -> None:
        # First wins, so a later error event or a replayed drain keeps the
        # first failure's line.
        if self._run.error is None:
            self._run.error = event.exception


def apply_events(db: Session, run: Run, events: Iterable[RunEvent]) -> Applied:
    """Fold a batch of run events into `run`'s job rows and progress fields.

    Mutates rows reached through a direct query (not `run.jobs`, which may
    already be loaded and stale) and the caller commits. A job id a row does
    not exist for yet is created on the spot (rule ``""`` until a `job_info`
    for it arrives), so `job_started` racing ahead of `job_info` never loses
    events.

    `Applied.failures` holds the jobs that failed without a traceback or
    plugin evidence, with the log paths their last `job_error` named (the
    row's `log_path` when none), for enrichment. A `workflow_started` header
    whose version is not `SCHEMA_VERSION` ends the batch there and is reported
    in `Applied.schema_mismatch`.
    """
    return _EventProjector(db, run).apply(events)


def failed_jobs_of(run: Run) -> list[RunJob]:
    """The run's failed jobs, earliest first by `finished_at`, then by job id."""
    failed = [job for job in run.jobs if job.status == RunJobStatus.FAILED]
    return sorted(
        failed, key=lambda job: (job.finished_at or _EPOCH, job.snakemake_job_id)
    )


def job_rows(db: Session, run_id: uuid.UUID) -> list[RunJob]:
    """Every job row for a run, in the same order as `Run.jobs`."""
    stmt = (
        select(RunJob).where(RunJob.run_id == run_id).order_by(RunJob.snakemake_job_id)
    )
    return list(db.scalars(stmt))


def earliest_failed_job(db: Session, run_id: uuid.UUID) -> RunJob | None:
    """The run's earliest failed job in one row, the head of `failed_jobs_of`.

    ``nulls_first`` is spelled out because Postgres sorts nulls last on ASC,
    and `failed_jobs_of` sorts a null finish as the epoch.
    """
    stmt = (
        select(RunJob)
        .where(RunJob.run_id == run_id, RunJob.status == RunJobStatus.FAILED)
        .order_by(RunJob.finished_at.asc().nulls_first(), RunJob.snakemake_job_id)
        .limit(1)
    )
    return db.scalars(stmt).first()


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


def _normalize(path: str) -> str:
    """``posixpath.normpath`` with the workdir itself (``.``) as ``""``."""
    normalized = posixpath.normpath(path)
    return "" if normalized == "." else normalized


def upstream_edges(jobs: Sequence[RunJob]) -> dict[int, list[tuple[int, str]]]:
    """Per job id, sorted (producer id, joining path) pairs on normalized paths."""
    producers: dict[str, set[int]] = {}
    for job in jobs:
        for path in job.outputs or []:
            producers.setdefault(_normalize(path), set()).add(job.snakemake_job_id)
    return {
        job.snakemake_job_id: sorted(
            {
                (producer, path)
                for path in map(_normalize, job.inputs or [])
                for producer in producers.get(path, ())
                if producer != job.snakemake_job_id
            }
        )
        for job in jobs
    }


def _in_workdir(path: str) -> bool:
    """A normalized path that is non-empty, relative and inside the workdir."""
    return (
        bool(path)
        and not path.startswith("/")
        and path != ".."
        and not path.startswith("../")
    )


def _workdir_relative(paths: Sequence[str] | None) -> list[str]:
    return [p for p in map(_normalize, paths or []) if _in_workdir(p)]


def jobs_response(db: Session, run: Run) -> RunJobsResponse:
    """The `GET /runs/{run_id}/jobs` payload: rows, per-rule aggregates, DAG."""
    jobs = job_rows(db, run.id)
    edges = upstream_edges(jobs)
    return RunJobsResponse(
        jobs=[
            RunJobResponse.model_validate(job).model_copy(
                update={
                    "upstream": sorted({j for j, _ in edges[job.snakemake_job_id]}),
                    "inputs": _workdir_relative(job.inputs),
                    "outputs": _workdir_relative(job.outputs),
                    "upstream_edges": [
                        JobEdge(job=j, path=p)
                        for j, p in edges[job.snakemake_job_id]
                        if _in_workdir(p)
                    ],
                }
            )
            for job in jobs
        ],
        rules=rule_aggregates(jobs),
        rulegraph=run.rulegraph,
    )


__all__ = [
    "Applied",
    "FailedJobLogs",
    "apply_events",
    "earliest_failed_job",
    "failed_jobs_of",
    "job_rows",
    "jobs_response",
    "rule_aggregates",
    "upstream_edges",
]
