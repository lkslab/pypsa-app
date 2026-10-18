"""Unit tests for ``services/runs/record.py``'s event projection.

``apply_events`` is exercised directly with synthetic event dicts (the shape
``runner.events.parse_events`` returns) and a plain DB session, the
seam the spec calls out: no Prefect, no backend, no plugin involved.
"""

from __future__ import annotations

import logging
import os
import uuid
from typing import TYPE_CHECKING

import pytest

from agent_contract.causes import CAUSE_CLASSES
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Project,
    Run,
    RunJobCache,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
)
from pypsa_app.backend.services.agent.bundle import settle_bundle_run
from pypsa_app.backend.services.runs.cause import VERDICT_HEADER
from pypsa_app.backend.services.runs.failures import failed_jobs_block
from pypsa_app.backend.services.runs.record import (
    TAIL_HEADER,
    FailedJobLogs,
    apply_events,
    exception_line,
    failed_job_of,
    failed_jobs_of,
    job_rows,
    rule_aggregates,
)
from runner.events import parse_events
from runner.plugin.snakemake_logger_plugin_pypsa_app import (
    LogHandler,
    LogHandlerSettings,
)
from tests.helpers import evidence
from tests.helpers.bundle import failed_run_with_job

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI
    from sqlalchemy.orm import Session


@pytest.fixture
def app(app_factory) -> FastAPI:
    """A migrated database plus the admin user; no HTTP router needed."""
    return app_factory()


def _run(db: Session, **kwargs: object) -> Run:
    project = Project(name="p")
    db.add(project)
    db.flush()
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
        **kwargs,
    )
    db.add(run)
    db.commit()
    return run


def _reload(db: Session, run: Run) -> Run:
    """A fresh ORM instance for the same row, so relationship caches don't
    hide whether a write actually reached the database."""
    db.expire_all()
    return db.get(Run, run.id)


class TestApplyEventsHappyPath:
    def test_full_sequence_yields_completed_rows_with_metadata_and_progress(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = [
            {"event": "rulegraph", "rulegraph": {"nodes": ["a"]}},
            {
                "event": "job_info",
                "jobid": 1,
                "rule": "solve",
                "wildcards": {"sample": "A"},
                "resources": {"mem_mb": 2000},
                "threads": 4,
                "shellcmd": "echo hi",
                "log": ["logs/1.log"],
                "benchmark": None,
            },
            {
                "event": "job_started",
                "jobs": [1],
                "ts": "2025-01-01T10:00:00+00:00",
            },
            {
                "event": "job_finished",
                "jobid": 1,
                "ts": "2025-01-01T10:05:00+00:00",
            },
            {"event": "progress", "done": 1, "total": 1},
        ]
        apply_events(db, run, events)
        db.commit()

        run = _reload(db, run)
        assert run.jobs_finished == 1
        assert run.total_job_count == 1
        assert run.rulegraph == {"nodes": ["a"]}
        (job,) = run.jobs
        assert job.rule == "solve"
        assert job.wildcards == {"sample": "A"}
        assert job.resources == {"mem_mb": 2000}
        assert job.threads == 4
        assert job.shellcmd == "echo hi"
        assert job.log_path == "logs/1.log"
        assert job.status == RunJobStatus.COMPLETED
        assert job.started_at.isoformat() == "2025-01-01T10:00:00"
        assert job.finished_at.isoformat() == "2025-01-01T10:05:00"
        assert job.wall_seconds == 300.0

    def test_replaying_the_same_events_twice_leaves_one_row_per_job_unchanged(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = [
            {
                "event": "job_info",
                "jobid": 1,
                "rule": "solve",
                "log": ["logs/1.log"],
            },
            {"event": "job_started", "jobs": [1], "ts": "2025-01-01T10:00:00+00:00"},
            {"event": "job_finished", "jobid": 1, "ts": "2025-01-01T10:05:00+00:00"},
        ]
        apply_events(db, run, events)
        db.commit()
        first = job_rows(db, run.id)
        assert len(first) == 1

        apply_events(db, run, events)
        db.commit()
        second = job_rows(db, run.id)
        assert len(second) == 1
        assert second[0].id == first[0].id
        assert second[0].wall_seconds == 300.0


_TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "/env/snakemake/caching/local.py", line 118, in fetch\n'
    "FileExistsError: [Errno 17] File exists: 'base.nc'"
)
_EXCEPTION_LINE = "FileExistsError: [Errno 17] File exists: 'base.nc'"
# Snakemake's `format_error` shape for a failing `run:` block: header, then
# message, then frame lines, the last of which is no exception line.
_RULE_EXCEPTION = (
    'CalledProcessError in file "/w/Snakefile", line 12:\n'
    "Command 'false' returned non-zero exit status 1.\n"
    '  File "/w/Snakefile", line 12, in __rule_solve\n'
    '  File "/usr/lib/python3.12/concurrent/futures/thread.py", line 59, in run\n'
    'RuleException in rule solve in file "/w/Snakefile", line 10:\n'
    "Command 'false' returned non-zero exit status 1.\n"
    '  File "/usr/lib/python3.12/concurrent/futures/thread.py", line 59, in run'
)
_RULE_EXCEPTION_LINE = (
    "CalledProcessError: Command 'false' returned non-zero exit status 1."
)

# A `shell:` rule's non-zero exit: a `RuleException:` wrapper over the
# frameless `format_error` header of its CalledProcessError.
_SHELL_EXIT = (
    "RuleException:\n"
    'CalledProcessError in file "/w/Snakefile", line 12:\n'
    "Command 'false'\n"
    "        echo done' returned non-zero exit status 1."
)


def _snakemake_error(message: str = _TRACEBACK) -> dict[str, object]:
    """The plugin's `error` event in Snakemake 9.27's real shape: class name
    only in `exception`, the formatted traceback as `message`, no rule, no
    `traceback` field."""
    return {
        "event": "error",
        "exception": "FileExistsError",
        "message": message,
        "rule": None,
        "traceback": None,
    }


def _paired_job_error(jobid: int, ts: str = "2025-01-01T10:05:00+00:00") -> dict:
    """A `job_error` the plugin paired with the `error` preceding it."""
    return {
        "event": "job_error",
        "jobid": jobid,
        "message": "Error in rule solve:",
        "exception": _EXCEPTION_LINE,
        "traceback": _TRACEBACK,
        "ts": ts,
    }


class TestApplyEventsErrorAttachment:
    def test_paired_job_error_stores_exception_and_traceback(self, db: Session) -> None:
        run = _run(db)
        events = [
            {"event": "job_info", "jobid": 1, "rule": "solve"},
            _snakemake_error(),
            _paired_job_error(1),
        ]
        apply_events(db, run, events)
        db.commit()

        run = _reload(db, run)
        assert run.error == _EXCEPTION_LINE
        (job,) = run.jobs
        assert job.status == RunJobStatus.FAILED
        assert job.error_message == f"{_EXCEPTION_LINE}\nError in rule solve:"
        assert job.traceback == _TRACEBACK

    def test_unpaired_job_error_keeps_the_bare_message(self, db: Session) -> None:
        run = _run(db)
        apply_events(
            db,
            run,
            [{"event": "job_error", "jobid": 1, "message": "Error in rule solve:"}],
        )
        db.commit()

        (job,) = _reload(db, run).jobs
        assert job.error_message == "Error in rule solve:"
        assert job.traceback is None

    def test_error_event_attaches_nothing_to_failed_jobs(self, db: Session) -> None:
        run = _run(db)
        events = [
            {"event": "job_info", "jobid": 1, "rule": "solve"},
            {"event": "job_info", "jobid": 2, "rule": "prepare"},
            {"event": "job_error", "jobid": 1, "message": "boom-1"},
            {"event": "job_error", "jobid": 2, "message": "boom-2"},
            {**_snakemake_error(), "rule": "solve", "traceback": "Traceback ..."},
        ]
        apply_events(db, run, events)
        db.commit()

        run = _reload(db, run)
        assert run.error == _EXCEPTION_LINE
        assert all(job.traceback is None for job in run.jobs)

    def test_first_error_wins_across_events_and_drains(self, db: Session) -> None:
        run = _run(db)
        apply_events(db, run, [_snakemake_error()])
        db.commit()
        apply_events(db, run, [_snakemake_error("Traceback\nValueError: later")])
        db.commit()

        assert _reload(db, run).error == _EXCEPTION_LINE

    def test_scheduler_level_error_without_jobs_sets_run_error(
        self, db: Session
    ) -> None:
        run = _run(db)
        apply_events(
            db, run, [{"event": "error", "exception": "WorkflowError", "message": ""}]
        )
        db.commit()

        run = _reload(db, run)
        assert run.error == "WorkflowError"
        assert run.jobs == []


class TestFailedJobLogs:
    def test_traceback_less_failure_lists_event_logs_in_order(
        self, db: Session
    ) -> None:
        run = _run(db)
        failed = apply_events(
            db,
            run,
            [
                {"event": "job_info", "jobid": 1, "rule": "solve"},
                {
                    "event": "job_error",
                    "jobid": 1,
                    "message": "see the log files",
                    "log": ["logs/a.log", "logs/a.log", 7, "slurm/out.log"],
                },
            ],
        )
        db.commit()

        assert [(f.job.snakemake_job_id, f.log_paths) for f in failed] == [
            (1, ["logs/a.log", "slurm/out.log"])
        ]
        assert isinstance(failed[0], FailedJobLogs)

    def test_scheduler_job_id_rides_on_the_failure_from_aux(self, db: Session) -> None:
        run = _run(db)
        failed = apply_events(
            db,
            run,
            [
                {
                    "event": "job_error",
                    "jobid": 1,
                    "message": "see the cluster log",
                    "log": [],
                    "aux": {"external_jobid": "5346061"},
                },
                {
                    "event": "job_error",
                    "jobid": 2,
                    "message": "local",
                    "log": ["logs/b.log"],
                    "aux": {"code": 1},
                },
                {"event": "job_error", "jobid": 3, "message": "odd", "aux": "x"},
            ],
        )

        assert [(f.job.snakemake_job_id, f.external_jobid) for f in failed] == [
            (1, "5346061"),
            (2, None),
            (3, None),
        ]

    def test_event_traceback_is_never_listed(self, db: Session) -> None:
        run = _run(db)
        failed = apply_events(
            db,
            run,
            [
                {
                    "event": "job_error",
                    "jobid": 1,
                    "message": "boom",
                    "traceback": "Traceback ...",
                    "log": ["logs/a.log"],
                }
            ],
        )

        assert failed == []

    def test_replay_keeps_an_enriched_row_and_does_not_list_it(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = [
            {"event": "job_info", "jobid": 1, "rule": "solve"},
            {
                "event": "job_error",
                "jobid": 1,
                "message": "Error in rule solve:",
                "log": ["logs/a.log"],
            },
        ]
        apply_events(db, run, events)
        db.commit()
        job = _reload(db, run).jobs[0]
        enriched = f"{TAIL_HEADER}logs/a.log (last 4096 bytes) ==\nboom"
        job.traceback = enriched
        job.error_message = f"ValueError: boom\n{job.error_message}"
        db.commit()

        replayed = apply_events(db, run, events)
        db.commit()

        job = _reload(db, run).jobs[0]
        assert replayed == []
        assert job.traceback == enriched
        assert job.error_message == "ValueError: boom\nError in rule solve:"

    def test_empty_log_falls_back_to_the_job_info_log_path(self, db: Session) -> None:
        run = _run(db)
        failed = apply_events(
            db,
            run,
            [
                {"event": "job_info", "jobid": 1, "rule": "r", "log": ["logs/x.log"]},
                {"event": "job_error", "jobid": 1, "message": "m", "log": []},
            ],
        )

        assert [f.log_paths for f in failed] == [["logs/x.log"]]

    def test_duplicate_failure_in_a_batch_yields_the_last_one(
        self, db: Session
    ) -> None:
        run = _run(db)
        failed = apply_events(
            db,
            run,
            [
                {"event": "job_error", "jobid": 1, "message": "m", "log": ["a.log"]},
                {"event": "job_error", "jobid": 1, "message": "m", "log": ["b.log"]},
            ],
        )

        assert [f.log_paths for f in failed] == [["b.log"]]


class TestFailedJobsOf:
    def test_orders_by_finish_then_job_id_and_matches_failed_job_of(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = [
            {"event": "job_info", "jobid": jobid, "rule": "solve"}
            for jobid in (1, 2, 3, 4)
        ] + [
            _paired_job_error(3, ts="2025-01-01T10:06:00+00:00"),
            _paired_job_error(2, ts="2025-01-01T10:05:00+00:00"),
            _paired_job_error(1, ts="2025-01-01T10:06:00+00:00"),
            {"event": "job_finished", "jobid": 4, "ts": "2025-01-01T10:01:00+00:00"},
        ]
        apply_events(db, run, events)
        db.commit()

        run = _reload(db, run)
        failed = failed_jobs_of(run)
        assert [job.snakemake_job_id for job in failed] == [2, 1, 3]
        assert failed[0] is failed_job_of(run)


class TestExceptionLine:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            (_TRACEBACK, _EXCEPTION_LINE),
            (_RULE_EXCEPTION, _RULE_EXCEPTION_LINE),
            (_SHELL_EXIT, "CalledProcessError: Command 'false'"),
            ('WorkflowError in file "/w/Snakefile", line 3.', "WorkflowError"),
            ("Error: bad API call", "Error: bad API call"),
            ("Error: no such rule.", "Error: no such rule."),
            (
                "Cancelling snakemake on user request.",
                "Cancelling snakemake on user request.",
            ),
            ("", None),
            (None, None),
        ],
    )
    def test_last_non_empty_line(self, text: str | None, expected: str | None) -> None:
        assert exception_line(text) == expected


class TestApplyEventsJobStartedRacesJobInfo:
    def test_job_started_before_job_info_creates_placeholder_later_filled(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = [
            {"event": "job_started", "jobs": [7], "ts": "2025-01-01T10:00:00+00:00"},
            {"event": "job_info", "jobid": 7, "rule": "solve", "threads": 2},
        ]
        apply_events(db, run, events)
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.rule == "solve"
        assert job.threads == 2
        assert job.status == RunJobStatus.RUNNING
        assert job.started_at is not None


class TestApplyEventsBenchmark:
    def test_benchmark_fills_metrics_and_overrides_computed_wall_seconds(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = [
            {"event": "job_info", "jobid": 1, "rule": "solve"},
            {"event": "job_started", "jobs": [1], "ts": "2025-01-01T10:00:00+00:00"},
            {"event": "job_finished", "jobid": 1, "ts": "2025-01-01T10:05:00+00:00"},
            {
                "event": "benchmark",
                "jobid": 1,
                "s": 12.5,
                "max_rss": 100.0,
                "cpu_time": 10.0,
                "io_in": 1.5,
                "io_out": None,
            },
        ]
        apply_events(db, run, events)
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.wall_seconds == 12.5
        assert job.max_rss_mb == 100.0
        assert job.cpu_seconds == 10.0
        assert job.io_in_mb == 1.5
        assert job.io_out_mb is None

    def test_replayed_job_finished_does_not_clobber_earlier_benchmark(
        self, db: Session
    ) -> None:
        """A `job_finished` re-applied in a later batch (offset-tail replay)
        must not overwrite a `wall_seconds` a `benchmark` already refined in
        an earlier batch.
        """
        run = _run(db)
        apply_events(
            db,
            run,
            [
                {"event": "job_info", "jobid": 1, "rule": "solve"},
                {
                    "event": "job_started",
                    "jobs": [1],
                    "ts": "2025-01-01T10:00:00+00:00",
                },
                {
                    "event": "job_finished",
                    "jobid": 1,
                    "ts": "2025-01-01T10:05:00+00:00",
                },
                {
                    "event": "benchmark",
                    "jobid": 1,
                    "s": 12.5,
                    "max_rss": 100.0,
                    "cpu_time": 10.0,
                    "io_in": None,
                    "io_out": None,
                },
            ],
        )
        db.commit()

        # A second, separate `apply_events` call replays just `job_finished`
        # (e.g. the tail chunk containing it was re-delivered).
        apply_events(
            db,
            run,
            [
                {
                    "event": "job_finished",
                    "jobid": 1,
                    "ts": "2025-01-01T10:05:00+00:00",
                },
            ],
        )
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.wall_seconds == 12.5


class TestApplyEventsCacheAndReason:
    def test_job_finished_with_cache_hit_sets_hit(self, db: Session) -> None:
        run = _run(db)
        events = [
            {"event": "job_info", "jobid": 1, "rule": "solve"},
            {"event": "job_finished", "jobid": 1, "cache": "hit"},
        ]
        apply_events(db, run, events)
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.cache == RunJobCache.HIT

    def test_job_finished_with_cache_stored_sets_stored(self, db: Session) -> None:
        run = _run(db)
        events = [
            {"event": "job_info", "jobid": 1, "rule": "solve"},
            {"event": "job_finished", "jobid": 1, "cache": "stored"},
        ]
        apply_events(db, run, events)
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.cache == RunJobCache.STORED

    def test_job_finished_without_cache_key_leaves_cache_none(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = [
            {"event": "job_info", "jobid": 1, "rule": "solve"},
            {"event": "job_finished", "jobid": 1},
        ]
        apply_events(db, run, events)
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.cache is None

    def test_job_finished_with_unknown_cache_value_leaves_cache_none(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = [
            {"event": "job_info", "jobid": 1, "rule": "solve"},
            {"event": "job_finished", "jobid": 1, "cache": "bogus"},
        ]
        apply_events(db, run, events)
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.cache is None

    def test_job_info_reason_lands_on_the_row(self, db: Session) -> None:
        run = _run(db)
        events = [
            {
                "event": "job_info",
                "jobid": 1,
                "rule": "solve",
                "reason": "Missing output files",
            },
        ]
        apply_events(db, run, events)
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.reason == "Missing output files"

    def test_replaying_cache_and_reason_events_twice_is_idempotent(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = [
            {"event": "job_info", "jobid": 1, "rule": "solve", "reason": "Rule solve"},
            {"event": "job_finished", "jobid": 1, "cache": "hit"},
        ]
        apply_events(db, run, events)
        db.commit()
        apply_events(db, run, events)
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.cache == RunJobCache.HIT
        assert job.reason == "Rule solve"


class TestRuleAggregates:
    def test_counts_max_sums_and_requested_memory(self, db: Session) -> None:
        run = _run(db)
        events = [
            {
                "event": "job_info",
                "jobid": 1,
                "rule": "solve",
                "resources": {"mem_mb": 1000},
            },
            {
                "event": "job_info",
                "jobid": 2,
                "rule": "solve",
                "resources": {"mem_mb": 2000},
            },
            {"event": "job_started", "jobs": [1, 2], "ts": "2025-01-01T10:00:00+00:00"},
            {"event": "job_finished", "jobid": 1, "ts": "2025-01-01T10:05:00+00:00"},
            {"event": "job_error", "jobid": 2, "message": "boom"},
            {
                "event": "benchmark",
                "jobid": 1,
                "s": 300.0,
                "max_rss": 50.0,
                "cpu_time": 20.0,
                "io_in": None,
                "io_out": None,
            },
        ]
        apply_events(db, run, events)
        db.commit()

        jobs = job_rows(db, run.id)
        (aggregate,) = rule_aggregates(jobs)
        assert aggregate.rule == "solve"
        assert aggregate.jobs == 2
        assert aggregate.completed == 1
        assert aggregate.failed == 1
        assert aggregate.wall_max_seconds == 300.0
        assert aggregate.wall_total_seconds == 300.0
        assert aggregate.peak_rss_mb == 50.0
        assert aggregate.cpu_seconds == 20.0
        assert aggregate.mem_mb_requested_max == 2000
        assert aggregate.cached == 0

    def test_cached_counts_only_hit_rows(self, db: Session) -> None:
        run = _run(db)
        events = [
            {"event": "job_info", "jobid": 1, "rule": "solve"},
            {"event": "job_info", "jobid": 2, "rule": "solve"},
            {"event": "job_info", "jobid": 3, "rule": "solve"},
            {"event": "job_finished", "jobid": 1, "cache": "hit"},
            {"event": "job_finished", "jobid": 2, "cache": "stored"},
            {"event": "job_finished", "jobid": 3},
        ]
        apply_events(db, run, events)
        db.commit()

        jobs = job_rows(db, run.id)
        (aggregate,) = rule_aggregates(jobs)
        assert aggregate.cached == 1


class TestFailedJobOf:
    def test_picks_the_earliest_failure(self, db: Session) -> None:
        run = _run(db)
        events = [
            {"event": "job_info", "jobid": 1, "rule": "a"},
            {"event": "job_info", "jobid": 2, "rule": "b"},
            {
                "event": "job_error",
                "jobid": 2,
                "message": "second",
                "ts": "2025-01-01T10:05:00+00:00",
            },
            {
                "event": "job_error",
                "jobid": 1,
                "message": "first",
                "ts": "2025-01-01T10:00:00+00:00",
            },
        ]
        apply_events(db, run, events)
        db.commit()

        run = _reload(db, run)
        failed = failed_job_of(run)
        assert failed is not None
        assert failed.snakemake_job_id == 1
        assert failed.error_message == "first"


class TestDeletingRunDeletesJobRows:
    def test_deleting_a_run_deletes_its_job_rows(self, db: Session) -> None:
        run = _run(db)
        apply_events(db, run, [{"event": "job_info", "jobid": 1, "rule": "solve"}])
        db.commit()
        run_id = run.id
        assert len(job_rows(db, run_id)) == 1

        db.delete(run)
        db.commit()

        with new_session() as fresh:
            assert job_rows(fresh, run_id) == []


def _evidence_job(db: Session, event: dict):
    run = _run(db)
    failures = apply_events(db, run, [event])
    db.commit()
    (job,) = _reload(db, run).jobs
    return job, failures, run


class TestApplyEventsEvidence:
    def test_scheduler_log_cause_and_class(self, db: Session) -> None:
        event = evidence.job_error_event(
            7,
            external_jobid="5346061",
            sections=[
                ("rule-log", "logs/solve.log", ""),
                (
                    "scheduler-log",
                    "logs/slurm-5346061.out",
                    evidence.SCHEDULER_LOG_ZENODO_504,
                ),
            ],
            sacct=None,
        )
        job, failures, _ = _evidence_job(db, event)

        assert failures == []
        assert job.cause == evidence.ZENODO_CAUSE
        assert job.cause_class == RunJobCauseClass.EXTERNAL_TRANSIENT
        assert job.scheduler_job_id == "5346061"
        assert job.traceback.index("logs/solve.log") < job.traceback.index(
            "scheduler job 5346061, "
        )
        assert job.error_message.startswith(f"{evidence.ZENODO_CAUSE}\n")

    @pytest.mark.parametrize(
        "tail",
        [
            (
                "HTTPError: 504 Server Error: Gateway Time-out for url: "
                "https://zenodo.org/api/records/4767098\n"
            ),
            (
                "Traceback (most recent call last):\n"
                '  File "scripts/retrieve.py", line 9, in <module>\n'
                "requests.exceptions.HTTPError: 504 Server Error: Gateway Time-out "
                "for url: https://zenodo.org/api/records/4767098\n"
            ),
        ],
        ids=["frameless", "traceback"],
    )
    def test_wrapper_exception_keeps_transient_class_from_rule_log_tail(
        self, db: Session, tail: str
    ) -> None:
        wrapper = (
            "CalledProcessError: Command 'python scripts/retrieve.py' "
            "returned non-zero exit status 1."
        )
        event = evidence.job_error_event(
            7,
            external_jobid=None,
            sections=[("rule-log", "logs/retrieve.log", tail)],
            sacct=None,
        )
        event["exception"] = wrapper
        job, _, _ = _evidence_job(db, event)

        assert job.cause == wrapper
        assert job.cause_class == RunJobCauseClass.EXTERNAL_TRANSIENT

    def test_sacct_oom_without_sections(self, db: Session) -> None:
        event = evidence.job_error_event(
            7, external_jobid="5346061", sections=[], sacct=evidence.SACCT_OOM
        )
        job, _, _ = _evidence_job(db, event)

        assert job.cause_class == RunJobCauseClass.RESOURCE_KILL
        assert job.traceback == (
            "== scheduler verdict (sacct job 5346061) ==\n"
            "State: OUT_OF_MEMORY\n"
            "ExitCode: 0:125\n"
            "Reason: None"
        )
        assert job.cause == "Slurm job 5346061 ended OUT_OF_MEMORY (exit code 0:125)"

    def test_solver_log(self, db: Session) -> None:
        event = evidence.job_error_event(
            7,
            external_jobid=None,
            sections=[
                ("rule-log", "logs/solve.log", evidence.RULE_LOG_SOLVER_INFEASIBLE)
            ],
            sacct=None,
        )
        job, _, _ = _evidence_job(db, event)

        assert job.cause_class == RunJobCauseClass.SOLVER
        assert job.scheduler_job_id is None

    def test_noise_is_unknown_with_bare_message(self, db: Session) -> None:
        event = evidence.job_error_event(
            7,
            external_jobid=None,
            sections=[("rule-log", "logs/solve.log", evidence.RULE_LOG_NOISE)],
            sacct=None,
        )
        job, _, _ = _evidence_job(db, event)

        assert job.cause_class == RunJobCauseClass.UNKNOWN
        assert job.cause is None
        assert job.error_message == event["message"]

    def test_node_fail_is_scheduler_infra(self, db: Session) -> None:
        event = evidence.job_error_event(
            7, external_jobid="12", sections=[], sacct=evidence.SACCT_NODE_FAIL
        )
        job, _, _ = _evidence_job(db, event)

        assert job.cause_class == RunJobCauseClass.SCHEDULER_INFRA

    def test_paired_traceback_keeps_exception_and_leads(self, db: Session) -> None:
        event = evidence.job_error_event(
            7,
            external_jobid=None,
            sections=[("rule-log", "logs/solve.log", evidence.RULE_LOG_NOISE)],
            sacct=None,
        )
        event["exception"] = "ValueError: boom"
        event["traceback"] = "Traceback (most recent call last):\nValueError: boom"
        job, failures, _ = _evidence_job(db, event)

        assert failures == []
        assert job.cause == "ValueError: boom"
        assert job.error_message.startswith("ValueError: boom\n")
        assert job.traceback.startswith("Traceback (most recent call last):")
        assert job.traceback.index("Traceback") < job.traceback.index(TAIL_HEADER)

    @pytest.mark.parametrize(
        "patch",
        [
            {"evidence": {"sections": 5, "signals": {}}},
            {"traceback": ["not", "a", "string"]},
            {"traceback": {"a": 1}},
            {"exception": ["ValueError"]},
            {"external_jobid": "9" * 80},
            {"external_jobid": "12; rm -rf"},
        ],
    )
    def test_malformed_evidence_does_not_crash(self, db: Session, patch: dict) -> None:
        event = evidence.job_error_event(
            7,
            external_jobid="5346061",
            sections=[("rule-log", "logs/solve.log", evidence.RULE_LOG_NOISE)],
            sacct=None,
        )
        event.update(patch)
        job, _, _ = _evidence_job(db, event)

        assert job.cause is None or isinstance(job.cause, str)
        assert job.traceback is None or isinstance(job.traceback, str)
        assert job.scheduler_job_id in (None, "5346061")

    def test_replay_is_idempotent(self, db: Session) -> None:
        event = evidence.job_error_event(
            7,
            external_jobid="5346061",
            sections=[
                ("scheduler-log", "logs/s.out", evidence.SCHEDULER_LOG_ZENODO_504)
            ],
            sacct=evidence.SACCT_OOM,
        )
        run = _run(db)
        apply_events(db, run, [event])
        db.commit()
        (first,) = _reload(db, run).jobs
        snapshot = (
            first.traceback,
            first.error_message,
            first.cause,
            first.cause_class,
        )
        apply_events(db, run, [event])
        db.commit()
        (second,) = _reload(db, run).jobs
        assert snapshot == (
            second.traceback,
            second.error_message,
            second.cause,
            second.cause_class,
        )

    def test_event_without_evidence_still_returns_failed_logs(
        self, db: Session
    ) -> None:
        run = _run(db)
        failures = apply_events(
            db,
            run,
            [{"event": "job_error", "jobid": 1, "message": "Error", "log": ["a.log"]}],
        )
        assert len(failures) == 1
        assert failures[0].job.cause_class is None


def test_plugin_to_bundle_verdict_chain(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Plugin `job_error` line -> `parse_events` -> `apply_events` ->
    `failed_jobs_block` and bundle settlement, on the Zenodo-504 failure."""
    work = tmp_path / "work"
    (work / "logs/slurm").mkdir(parents=True)
    (work / "logs/solve.log").write_text("")
    (work / "logs/slurm/smk-build_gas_input_locations-5346061.out").write_text(
        evidence.SCHEDULER_LOG_ZENODO_504
    )
    monkeypatch.chdir(work)
    bin_dir = tmp_path / "bin"
    evidence.write_sacct_stub(bin_dir, "FAILED|1:0|None")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    events_path = tmp_path / "events.jsonl"
    handler = LogHandler(
        common_settings=object(),  # type: ignore[arg-type]
        settings=LogHandlerSettings(events=str(events_path)),
    )
    log_record = logging.LogRecord("snakemake", logging.ERROR, "", 0, "", (), None)
    log_record.event = "job_error"  # type: ignore[attr-defined]
    log_record.msg = "Error in rule build_gas_input_locations:"
    log_record.jobid = 3  # type: ignore[attr-defined]
    log_record.rule_name = "build_gas_input_locations"  # type: ignore[attr-defined]
    log_record.log = ["logs/solve.log"]  # type: ignore[attr-defined]
    log_record.shellcmd = None  # type: ignore[attr-defined]
    log_record.aux = {"external_jobid": 5346061}  # type: ignore[attr-defined]
    log_record.thread = 1
    handler.emit(log_record)
    handler.close()

    run, project, _session = failed_run_with_job(db, tmp_path, None)
    assert apply_events(db, run, parse_events(events_path.read_text())) == []
    db.commit()
    db.refresh(run)

    (job,) = run.jobs
    assert job.scheduler_job_id == "5346061"
    assert job.cause_class == RunJobCauseClass.EXTERNAL_TRANSIENT
    assert job.cause == evidence.ZENODO_CAUSE
    rule_log = job.traceback.index(TAIL_HEADER + "logs/solve.log")
    scheduler_log = job.traceback.index("scheduler job 5346061, ")
    verdict = job.traceback.index(VERDICT_HEADER)
    assert rule_log < scheduler_log < verdict
    assert "State: FAILED" in job.traceback[verdict:]

    assert "[external-transient]" in failed_jobs_block(project, [job])
    assert settle_bundle_run(db, run).text.startswith("Bundle verdict: transient")


def test_cause_class_enum_matches_contract() -> None:
    assert {c.value for c in RunJobCauseClass} == set(CAUSE_CLASSES)
