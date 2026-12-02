"""Unit tests for ``services/runs/record.py``'s event projection.

``apply_events`` is exercised directly with typed events (the dataclasses
``runner.events.parse_events`` returns) and a plain DB session, with no backend
involved.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import uuid
from datetime import timedelta, timezone
from typing import TYPE_CHECKING, get_args

import pytest

from pypsa_app.backend.agent.diagnostician import Diagnosis
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Project,
    Run,
    RunJob,
    RunJobCache,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
)
from pypsa_app.backend.services.runs.evidence import TAIL_HEADER, VERDICT_HEADER
from pypsa_app.backend.services.runs.failures import failed_jobs_block
from pypsa_app.backend.services.runs.record import (
    FailedJobLogs,
    _EventProjector,
    apply_events,
    earliest_failed_job,
    failed_jobs_of,
    job_rows,
    rule_aggregates,
    upstream_edges,
)
from pypsa_app.backend.services.study.settle import settle_study_run
from runner.events import (
    JobError,
    Rulegraph,
    RunEvent,
    Section,
    WorkflowStarted,
    parse_events,
)
from runner.plugin.snakemake_logger_plugin_pypsa_app import (
    EVENT_NAMES,
    LogHandler,
    LogHandlerSettings,
)
from tests.support import evidence
from tests.support.events import (
    TS,
    benchmark,
    error,
    job_finished,
    job_info,
    job_started,
    progress,
    workflow_started,
)
from tests.support.study import failed_run_with_job
from tests.support.waiting import fs_clock_past

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

T1 = TS + timedelta(minutes=1)
T5 = TS + timedelta(minutes=5)
T6 = TS + timedelta(minutes=6)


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


def _job_error(jobid: int, message: str = "Error in rule solve:", **fields) -> JobError:
    defaults = {
        "ts": TS,
        "exception": None,
        "traceback": None,
        "log": [],
        "external_jobid": None,
        "sections": [],
        "sacct": None,
    }
    return JobError(jobid=jobid, message=message, **{**defaults, **fields})


class TestApplyEventsHappyPath:
    def test_full_sequence_yields_completed_rows_with_metadata_and_progress(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = [
            Rulegraph(ts=TS, rulegraph={"nodes": ["a"]}),
            job_info(
                1,
                wildcards={"sample": "A"},
                resources={"mem_mb": 2000},
                threads=4,
                shellcmd="echo hi",
                log=["logs/1.log"],
                input=["a.txt"],
                output=["b.txt", "c.txt"],
            ),
            job_started(1),
            job_finished(1, ts=T5),
            progress(1, 1),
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
        assert job.inputs == ["a.txt"]
        assert job.outputs == ["b.txt", "c.txt"]
        assert job.status == RunJobStatus.COMPLETED
        assert job.started_at.isoformat() == "2025-01-01T10:00:00"
        assert job.finished_at.isoformat() == "2025-01-01T10:05:00"
        assert job.wall_seconds == 300.0

    def test_replaying_the_same_events_twice_leaves_one_row_per_job_unchanged(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = [
            job_info(1, log=["logs/1.log"]),
            job_started(1),
            job_finished(1, ts=T5),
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

    def test_aware_timestamps_are_stored_as_naive_utc(self, db: Session) -> None:
        run = _run(db)
        local = TS.astimezone(timezone(timedelta(hours=2)))
        apply_events(db, run, [job_started(1, ts=local)])
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.started_at.isoformat() == "2025-01-01T10:00:00"


class TestEventNameParity:
    def test_recorder_handles_every_event_name_but_the_header(self) -> None:
        missing = [
            name
            for name in sorted(EVENT_NAMES - {"workflow_started"})
            if not callable(getattr(_EventProjector, f"_apply_{name}", None))
        ]
        assert missing == []

    def test_apply_dispatches_every_event_type_to_its_handler(
        self, db: Session
    ) -> None:
        projector = _EventProjector(db, _run(db))
        handled: list[str] = []
        names = {
            cls.__dataclass_fields__["event"].default: cls
            for cls in get_args(RunEvent)
            if cls is not WorkflowStarted
        }
        for name in names:
            setattr(projector, f"_apply_{name}", lambda _e, n=name: handled.append(n))
        # The match arms test class identity only, so field-less instances route.
        projector.apply([object.__new__(cls) for cls in names.values()])
        assert handled == list(names)
        assert set(names) == EVENT_NAMES - {"workflow_started"}


class TestSchemaHeader:
    def test_matching_header_is_a_no_op(self, db: Session) -> None:
        run = _run(db)
        applied = apply_events(
            db,
            run,
            [workflow_started(), progress(1, 2)],
        )
        db.commit()

        assert applied.schema_mismatch is None
        assert _reload(db, run).jobs_finished == 1

    def test_wrong_header_reports_the_version_and_applies_nothing_after_it(
        self, db: Session
    ) -> None:
        run = _run(db)
        applied = apply_events(
            db,
            run,
            [
                progress(1, 2),
                workflow_started(1),
                progress(2, 2),
                job_info(1),
            ],
        )
        db.commit()

        assert applied.schema_mismatch == 1
        run = _reload(db, run)
        assert run.jobs_finished == 1
        assert run.jobs == []


_TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "/env/snakemake/caching/local.py", line 118, in fetch\n'
    "FileExistsError: [Errno 17] File exists: 'base.nc'"
)
_EXCEPTION_LINE = "FileExistsError: [Errno 17] File exists: 'base.nc'"


def _paired_job_error(jobid: int, ts=T5) -> JobError:
    """A `job_error` the plugin paired with the `error` preceding it."""
    return _job_error(jobid, exception=_EXCEPTION_LINE, traceback=_TRACEBACK, ts=ts)


class TestApplyEventsErrorAttachment:
    def test_paired_job_error_stores_exception_and_traceback(self, db: Session) -> None:
        run = _run(db)
        events = [
            job_info(1),
            error(_TRACEBACK, exception=_EXCEPTION_LINE),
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
        apply_events(db, run, [_job_error(1)])
        db.commit()

        (job,) = _reload(db, run).jobs
        assert job.error_message == "Error in rule solve:"
        assert job.traceback is None

    def test_error_event_attaches_nothing_to_failed_jobs(self, db: Session) -> None:
        run = _run(db)
        events = [
            job_info(1),
            job_info(2, rule="prepare"),
            _job_error(1, "boom-1"),
            _job_error(2, "boom-2"),
            error(_TRACEBACK, exception=_EXCEPTION_LINE),
        ]
        apply_events(db, run, events)
        db.commit()

        run = _reload(db, run)
        assert run.error == _EXCEPTION_LINE
        assert all(job.traceback is None for job in run.jobs)

    def test_first_error_wins_across_events_and_drains(self, db: Session) -> None:
        run = _run(db)
        apply_events(db, run, [error(_TRACEBACK, exception=_EXCEPTION_LINE)])
        db.commit()
        apply_events(db, run, [error("later", exception="ValueError: later")])
        db.commit()

        assert _reload(db, run).error == _EXCEPTION_LINE

    def test_scheduler_level_error_without_jobs_sets_run_error(
        self, db: Session
    ) -> None:
        run = _run(db)
        apply_events(db, run, [error("", exception="WorkflowError")])
        db.commit()

        run = _reload(db, run)
        assert run.error == "WorkflowError"
        assert run.jobs == []


class TestFailedJobLogs:
    def test_traceback_less_failure_lists_event_logs_in_order(
        self, db: Session
    ) -> None:
        run = _run(db)
        applied = apply_events(
            db,
            run,
            [
                job_info(1),
                _job_error(
                    1,
                    "see the log files",
                    log=["logs/a.log", "logs/a.log", "slurm/out.log"],
                ),
            ],
        )
        db.commit()

        assert [(f.job.snakemake_job_id, f.log_paths) for f in applied.failures] == [
            (1, ["logs/a.log", "slurm/out.log"])
        ]
        assert isinstance(applied.failures[0], FailedJobLogs)

    def test_event_traceback_is_never_listed(self, db: Session) -> None:
        run = _run(db)
        applied = apply_events(
            db,
            run,
            [_job_error(1, "boom", traceback="Traceback ...", log=["logs/a.log"])],
        )

        assert applied.failures == []

    def test_empty_sections_and_no_sacct_still_list_the_job(self, db: Session) -> None:
        run = _run(db)
        applied = apply_events(
            db, run, [_job_error(1, "m", log=["a.log"], sections=[], sacct=None)]
        )

        assert [f.log_paths for f in applied.failures] == [["a.log"]]

    def test_evidence_less_error_keeps_scheduler_id_and_exception_cause(
        self, db: Session
    ) -> None:
        run = _run(db)
        apply_events(
            db,
            run,
            [
                _job_error(
                    1,
                    log=["a.log"],
                    external_jobid="4242",
                    exception="MemoryError: out of memory",
                )
            ],
        )
        db.commit()

        job = _reload(db, run).jobs[0]
        assert job.scheduler_job_id == "4242"
        assert job.cause == "MemoryError: out of memory"
        assert job.cause_class is not None

    def test_replay_keeps_an_enriched_row_and_does_not_list_it(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = [job_info(1), _job_error(1, log=["logs/a.log"])]
        apply_events(db, run, events)
        db.commit()
        job = _reload(db, run).jobs[0]
        enriched = f"{TAIL_HEADER}logs/a.log (last 4 of 4 bytes) ==\nboom"
        job.traceback = enriched
        job.error_message = f"ValueError: boom\n{job.error_message}"
        db.commit()

        replayed = apply_events(db, run, events)
        db.commit()

        job = _reload(db, run).jobs[0]
        assert replayed.failures == []
        assert job.traceback == enriched
        assert job.error_message == "ValueError: boom\nError in rule solve:"

    def test_empty_log_falls_back_to_the_job_info_log_path(self, db: Session) -> None:
        run = _run(db)
        applied = apply_events(
            db, run, [job_info(1, "r", log=["logs/x.log"]), _job_error(1, "m")]
        )

        assert [f.log_paths for f in applied.failures] == [["logs/x.log"]]

    def test_duplicate_failure_in_a_batch_yields_the_last_one(
        self, db: Session
    ) -> None:
        run = _run(db)
        applied = apply_events(
            db,
            run,
            [
                _job_error(1, "m", log=["a.log"]),
                _job_error(1, "m", log=["b.log"]),
            ],
        )

        assert [f.log_paths for f in applied.failures] == [["b.log"]]


class TestFailedJobsOf:
    def test_orders_by_finish_then_job_id_and_matches_earliest_failed_job(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = [job_info(jobid) for jobid in (1, 2, 3, 4)] + [
            _paired_job_error(3, ts=T6),
            _paired_job_error(2, ts=T5),
            _paired_job_error(1, ts=T6),
            job_finished(4, ts=T1),
        ]
        apply_events(db, run, events)
        db.commit()

        run = _reload(db, run)
        failed = failed_jobs_of(run)
        assert [job.snakemake_job_id for job in failed] == [2, 1, 3]
        assert failed[0] is earliest_failed_job(db, run.id)


class TestApplyEventsJobStartedRacesJobInfo:
    def test_job_started_before_job_info_creates_placeholder_later_filled(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = [job_started(7), job_info(7, threads=2)]
        apply_events(db, run, events)
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.rule == "solve"
        assert job.threads == 2
        assert job.status == RunJobStatus.RUNNING
        assert job.started_at is not None


class TestApplyEventsRetry:
    """Snakemake retries a failed job under the same job id: `job_error`,
    then `job_started` and `job_finished` (or another `job_error`)."""

    def test_unretried_failure_without_evidence_is_listed(self, db: Session) -> None:
        run = _run(db)
        applied = apply_events(
            db,
            run,
            [
                job_info(1),
                job_started(1),
                _job_error(
                    1, exception="ValueError: boom", log=["a.log"], external_jobid="42"
                ),
            ],
        )
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.status == RunJobStatus.FAILED
        assert job.error_message == "ValueError: boom\nError in rule solve:"
        assert job.cause is not None
        assert job.finished_at is not None
        assert job.scheduler_job_id == "42"
        assert [(f.job.snakemake_job_id, f.log_paths) for f in applied.failures] == [
            (1, ["a.log"])
        ]

    def test_unretried_failure_with_evidence_is_not_listed(self, db: Session) -> None:
        run = _run(db)
        applied = apply_events(
            db,
            run,
            [
                job_info(1),
                job_started(1),
                evidence.job_error_event(
                    1, external_jobid="5346061", sections=[], sacct=evidence.SACCT_OOM
                ),
            ],
        )
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.status == RunJobStatus.FAILED
        assert job.traceback is not None
        assert job.cause is not None
        assert applied.failures == []

    def test_replay_from_job_started_keeps_an_enriched_row_and_does_not_list_it(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = [job_info(1), job_started(1), _job_error(1, log=["logs/a.log"])]
        apply_events(db, run, events)
        db.commit()
        job = _reload(db, run).jobs[0]
        enriched = f"{TAIL_HEADER}logs/a.log (last 4 of 4 bytes) ==\nboom"
        job.traceback = enriched
        job.error_message = f"ValueError: boom\n{job.error_message}"
        db.commit()

        replayed = apply_events(db, run, events)
        db.commit()

        job = _reload(db, run).jobs[0]
        assert replayed.failures == []
        assert job.traceback == enriched
        assert job.error_message == "ValueError: boom\nError in rule solve:"

    def test_replayed_completed_job_keeps_benchmark_and_cache(
        self, db: Session
    ) -> None:
        run = _run(db)
        apply_events(
            db,
            run,
            [
                job_info(1),
                job_started(1, ts=TS),
                job_finished(1, cache="hit", ts=T5),
                benchmark(1, s=12.5),
            ],
        )
        db.commit()

        apply_events(
            db, run, [job_started(1, ts=TS), job_finished(1, cache="hit", ts=T5)]
        )
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.status == RunJobStatus.COMPLETED
        assert job.wall_seconds == 12.5
        assert job.cache == RunJobCache.HIT
        assert job.started_at == TS.replace(tzinfo=None)
        assert job.finished_at == T5.replace(tzinfo=None)

    @staticmethod
    def _retry_success() -> list[RunEvent]:
        return [
            job_info(1),
            job_started(1, ts=TS),
            _job_error(
                1,
                exception="ValueError: boom",
                log=["a.log"],
                external_jobid="42",
                ts=T1,
            ),
            job_started(1, ts=T5),
            job_finished(1, ts=T6),
        ]

    @staticmethod
    def _assert_clean_success(job: RunJob) -> None:
        assert job.status == RunJobStatus.COMPLETED
        assert job.error_message is None
        assert job.traceback is None
        assert job.cause is None
        assert job.cause_class is None
        assert job.scheduler_job_id is None
        assert job.started_at == T5.replace(tzinfo=None)
        assert job.finished_at == T6.replace(tzinfo=None)
        assert job.wall_seconds == 60

    def test_successful_retry_in_one_batch_is_clean(self, db: Session) -> None:
        run = _run(db)
        applied = apply_events(db, run, self._retry_success())
        db.commit()

        (job,) = job_rows(db, run.id)
        self._assert_clean_success(job)
        assert applied.failures == []

    @pytest.mark.parametrize("enriched", [False, True], ids=["bare", "enriched"])
    def test_successful_retry_across_batches_is_clean(
        self,
        db: Session,
        enriched: bool,  # noqa: FBT001
    ) -> None:
        run = _run(db)
        events = self._retry_success()
        first = apply_events(db, run, events[:3])
        db.commit()
        assert [f.job.snakemake_job_id for f in first.failures] == [1]
        if enriched:
            job = _reload(db, run).jobs[0]
            job.traceback = f"{TAIL_HEADER}a.log (last 4 of 4 bytes) ==\nboom"
            job.error_message = f"ValueError: boom\n{job.error_message}"
            db.commit()

        second = apply_events(db, run, events[3:])
        db.commit()

        (job,) = job_rows(db, run.id)
        self._assert_clean_success(job)
        assert second.failures == []

    def test_successful_retry_clears_the_failed_attempts_scheduler_id(
        self, db: Session
    ) -> None:
        run = _run(db)
        apply_events(
            db,
            run,
            [
                job_info(1),
                job_started(1, ts=TS),
                _job_error(1, exception="ValueError: boom", external_jobid="42", ts=T1),
                job_started(1, ts=T5),
                job_finished(1, ts=T6),
            ],
        )
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.status == RunJobStatus.COMPLETED
        assert job.scheduler_job_id is None

    def test_failed_retry_keeps_only_the_last_attempt(self, db: Session) -> None:
        run = _run(db)
        applied = apply_events(
            db,
            run,
            [
                job_info(1),
                job_started(1, ts=TS),
                _job_error(
                    1,
                    exception="ValueError: boom",
                    log=["a.log"],
                    external_jobid="41",
                    ts=T1,
                ),
                job_started(1, ts=T5),
                _job_error(
                    1,
                    "Error in rule solve: second",
                    log=["b.log"],
                    external_jobid="42",
                    ts=T6,
                ),
            ],
        )
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.status == RunJobStatus.FAILED
        assert job.error_message == "Error in rule solve: second"
        assert job.finished_at == T6.replace(tzinfo=None)
        assert job.cause is None
        assert job.cause_class is None
        assert job.scheduler_job_id == "42"
        assert [(f.job.snakemake_job_id, f.log_paths) for f in applied.failures] == [
            (1, ["b.log"])
        ]

    def test_failed_retry_on_a_local_backend_has_no_scheduler_id(
        self, db: Session
    ) -> None:
        run = _run(db)
        apply_events(
            db,
            run,
            [
                job_info(1),
                job_started(1, ts=TS),
                _job_error(1, exception="ValueError: boom", external_jobid="41", ts=T1),
                job_started(1, ts=T5),
                _job_error(1, "Error in rule solve: second", ts=T6),
            ],
        )
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.status == RunJobStatus.FAILED
        assert job.scheduler_job_id is None

    def test_failed_retry_with_evidence_keeps_only_its_evidence(
        self, db: Session
    ) -> None:
        run = _run(db)
        retry_error = dataclasses.replace(
            evidence.job_error_event(
                1, external_jobid="5346061", sections=[], sacct=evidence.SACCT_OOM
            ),
            ts=T6,
        )
        applied = apply_events(
            db,
            run,
            [
                job_info(1),
                job_started(1, ts=TS),
                _job_error(1, exception="ValueError: boom", log=["a.log"], ts=T1),
                job_started(1, ts=T5),
                retry_error,
            ],
        )
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.status == RunJobStatus.FAILED
        assert job.cause_class == RunJobCauseClass.RESOURCE_KILL
        assert "OUT_OF_MEMORY" in job.traceback
        assert "ValueError" not in job.error_message
        assert applied.failures == []

    def test_full_replay_of_a_successful_retry_leaves_the_row_unchanged(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = self._retry_success()
        apply_events(db, run, events)
        db.commit()

        def snapshot() -> tuple:
            (job,) = job_rows(db, run.id)
            return (
                job.status,
                job.error_message,
                job.traceback,
                job.cause,
                job.cause_class,
                job.started_at,
                job.finished_at,
                job.wall_seconds,
                job.scheduler_job_id,
            )

        before = snapshot()
        replayed = apply_events(db, run, events)
        db.commit()
        db.expire_all()

        assert snapshot() == before
        assert replayed.failures == []

    def test_full_replay_of_a_failed_retry_keeps_its_enrichment(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = [
            job_info(1),
            job_started(1, ts=TS),
            _job_error(1, exception="ValueError: boom", log=["a.log"], ts=T1),
            job_started(1, ts=T5),
            _job_error(1, log=["b.log"], ts=T6),
        ]
        apply_events(db, run, events)
        db.commit()
        job = _reload(db, run).jobs[0]
        enriched = f"{TAIL_HEADER}b.log (last 4 of 4 bytes) ==\nboom"
        job.traceback = enriched
        job.error_message = f"ValueError: boom\n{job.error_message}"
        db.commit()

        replayed = apply_events(db, run, events)
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.status == RunJobStatus.FAILED
        assert job.traceback == enriched
        assert job.error_message == "ValueError: boom\nError in rule solve:"
        assert job.finished_at == T6.replace(tzinfo=None)
        assert replayed.failures == []


class TestApplyEventsBenchmark:
    def test_benchmark_fills_metrics_and_overrides_computed_wall_seconds(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = [
            job_info(1),
            job_started(1),
            job_finished(1, ts=T5),
            benchmark(1, s=12.5, max_rss=100.0, cpu_time=10.0, io_in=1.5),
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
                job_info(1),
                job_started(1),
                job_finished(1, ts=T5),
                benchmark(1, s=12.5, max_rss=100.0, cpu_time=10.0),
            ],
        )
        db.commit()

        # A second, separate `apply_events` call replays just `job_finished`
        # (e.g. the tail chunk containing it was re-delivered).
        apply_events(db, run, [job_finished(1, ts=T5)])
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.wall_seconds == 12.5


class TestApplyEventsCacheAndReason:
    @pytest.mark.parametrize(
        ("cache", "expected"),
        [("hit", RunJobCache.HIT), ("stored", RunJobCache.STORED), (None, None)],
    )
    def test_job_finished_cache_outcome_lands_on_the_row(
        self, db: Session, cache, expected
    ) -> None:
        run = _run(db)
        apply_events(db, run, [job_info(1), job_finished(1, cache=cache)])
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.cache == expected

    def test_job_info_reason_lands_on_the_row(self, db: Session) -> None:
        run = _run(db)
        apply_events(db, run, [job_info(1, reason="Missing output files")])
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.reason == "Missing output files"

    def test_replaying_cache_and_reason_events_twice_is_idempotent(
        self, db: Session
    ) -> None:
        run = _run(db)
        events = [job_info(1, reason="Rule solve"), job_finished(1, cache="hit")]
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
            job_info(1, resources={"mem_mb": 1000}),
            job_info(2, resources={"mem_mb": 2000}),
            job_started(1, 2),
            job_finished(1, ts=T5),
            _job_error(2, "boom"),
            benchmark(1, s=300.0, max_rss=50.0, cpu_time=20.0),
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
            job_info(1),
            job_info(2),
            job_info(3),
            job_finished(1, cache="hit"),
            job_finished(2, cache="stored"),
            job_finished(3),
        ]
        apply_events(db, run, events)
        db.commit()

        jobs = job_rows(db, run.id)
        (aggregate,) = rule_aggregates(jobs)
        assert aggregate.cached == 1


def _edge_job(
    jobid: int, inputs: list[str] | None = None, outputs: list[str] | None = None
) -> RunJob:
    return RunJob(
        snakemake_job_id=jobid,
        rule="r",
        status=RunJobStatus.COMPLETED,
        inputs=inputs,
        outputs=outputs,
    )


def upstream_ids(jobs: list[RunJob]) -> dict[int, list[int]]:
    return {
        jobid: sorted({producer for producer, _ in edges})
        for jobid, edges in upstream_edges(jobs).items()
    }


class TestUpstreamIds:
    def test_shared_path_gives_the_producer(self) -> None:
        jobs = [_edge_job(1, outputs=["a"]), _edge_job(2, inputs=["a"])]
        assert upstream_ids(jobs) == {1: [], 2: [1]}

    def test_unproduced_input_adds_nothing(self) -> None:
        assert upstream_ids([_edge_job(1, inputs=["raw"])]) == {1: []}

    def test_fan_in_is_sorted_deduplicated_and_skips_self(self) -> None:
        jobs = [
            _edge_job(5, inputs=["b", "a", "b", "own"], outputs=["own"]),
            _edge_job(3, outputs=["b", "a"]),
            _edge_job(1, outputs=["a"]),
        ]
        assert upstream_ids(jobs)[5] == [1, 3]

    def test_edges_join_and_report_normalized_paths(self) -> None:
        jobs = [_edge_job(1, outputs=["./x"]), _edge_job(2, inputs=["d/../x"])]
        assert upstream_edges(jobs)[2] == [(1, "x")]

    def test_row_without_lists_has_no_edges(self) -> None:
        assert upstream_ids([_edge_job(1)]) == {1: []}


class TestEarliestFailedJob:
    def test_picks_the_earliest_failure(self, db: Session) -> None:
        run = _run(db)
        events = [
            job_info(1, "a"),
            job_info(2, "b"),
            _job_error(2, "second", ts=T5),
            _job_error(1, "first", ts=TS),
        ]
        apply_events(db, run, events)
        db.commit()

        failed = earliest_failed_job(db, run.id)
        assert failed is not None
        assert failed.snakemake_job_id == 1
        assert failed.error_message == "first"

    def test_a_null_finish_sorts_first(self, db: Session) -> None:
        run = _run(db)
        db.add(
            RunJob(
                run_id=run.id,
                snakemake_job_id=1,
                rule="a",
                status=RunJobStatus.FAILED,
                finished_at=TS,
            )
        )
        db.add(
            RunJob(
                run_id=run.id,
                snakemake_job_id=2,
                rule="b",
                status=RunJobStatus.FAILED,
                finished_at=None,
            )
        )
        db.commit()

        run = _reload(db, run)
        failed = earliest_failed_job(db, run.id)
        assert failed is not None
        assert failed.snakemake_job_id == 2
        assert failed is failed_jobs_of(run)[0]

    def test_returns_none_without_a_failed_job(self, db: Session) -> None:
        run = _run(db)
        apply_events(db, run, [job_info(1), job_finished(1, ts=T1)])
        db.commit()

        assert earliest_failed_job(db, run.id) is None


class TestDeletingRunDeletesJobRows:
    def test_deleting_a_run_deletes_its_job_rows(self, db: Session) -> None:
        run = _run(db)
        apply_events(db, run, [job_info(1)])
        db.commit()
        run_id = run.id
        assert len(job_rows(db, run_id)) == 1

        db.delete(run)
        db.commit()

        with new_session() as fresh:
            assert job_rows(fresh, run_id) == []


def _evidence_job(db: Session, event: JobError):
    run = _run(db)
    failures = apply_events(db, run, [event]).failures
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
        event = dataclasses.replace(event, exception=wrapper)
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
        assert job.error_message == event.message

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
        event = dataclasses.replace(
            event,
            exception="ValueError: boom",
            traceback="Traceback (most recent call last):\nValueError: boom",
        )
        job, failures, _ = _evidence_job(db, event)

        assert failures == []
        assert job.cause == "ValueError: boom"
        assert job.error_message.startswith("ValueError: boom\n")
        assert job.traceback.startswith("Traceback (most recent call last):")
        assert job.traceback.index("Traceback") < job.traceback.index(TAIL_HEADER)

    def test_label_shows_the_tail_and_full_size(self, db: Session) -> None:
        event = _job_error(
            7,
            sections=[
                Section(kind="rule-log", path="big.log", size=10240, tail="b" * 4096)
            ],
        )
        job, _, _ = _evidence_job(db, event)

        assert job.traceback.startswith(
            f"{TAIL_HEADER}big.log (last 4096 of 10240 bytes) =="
        )

    def test_scheduler_label_names_the_job(self, db: Session) -> None:
        event = evidence.job_error_event(
            7,
            external_jobid="5346061",
            sections=[("scheduler-log", "logs/s.out", "abc")],
            sacct=None,
        )
        job, _, _ = _evidence_job(db, event)

        assert job.traceback.startswith(
            f"{TAIL_HEADER}logs/s.out (scheduler job 5346061, last 3 of 3 bytes) =="
        )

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
        failures = apply_events(db, run, [_job_error(1, "Error", log=["a.log"])])
        assert len(failures.failures) == 1
        assert failures.failures[0].job.cause_class is None


def test_every_event_kind_through_the_plugin_into_rows(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real handler -> JSONL -> `parse_events` -> `apply_events`: rows,
    progress, rulegraph, cache, benchmark and `run.error` in one sequence."""
    monkeypatch.chdir(tmp_path)
    cache_root = tmp_path / "cache"
    cache_root.mkdir()
    cached = cache_root / "abc"
    cached.write_text("cached")
    (tmp_path / "out.txt").symlink_to(cached)
    bench = tmp_path / "bench.tsv"
    bench.write_text("s\tmax_rss\tcpu_time\tio_in\tio_out\n12.5\t100.0\t10.0\t1.5\t-\n")

    def record(event: str, **attrs: object) -> logging.LogRecord:
        log_record = logging.LogRecord("snakemake", logging.INFO, "", 0, "", (), None)
        log_record.event = event  # type: ignore[attr-defined]
        log_record.created = TS.timestamp()
        log_record.thread = 1
        for key, value in attrs.items():
            setattr(log_record, key, value)
        return log_record

    events_path = tmp_path / "events.jsonl"

    handler = LogHandler(
        common_settings=object(),  # type: ignore[arg-type]
        settings=LogHandlerSettings(
            events=str(events_path), cache_root=str(cache_root)
        ),
    )
    for log_record in [
        record("workflow_started"),
        record("rulegraph", rulegraph={"nodes": ["a"]}),
        record(
            "job_info",
            jobid=1,
            rule_name="solve",
            output=["out.txt"],
            benchmark=str(bench),
            log=["logs/1.log"],
            reason="Missing output files",
        ),
        record("job_info", jobid=2, rule_name="prepare"),
        record("job_started", jobs=[1, 2]),
        record("job_finished", job_id=1),
        record("error", msg=_TRACEBACK, exception="FileExistsError"),
        record("job_error", msg="Error in rule prepare:", jobid=2, log=[]),
        record("progress", done=1, total=2),
    ]:
        if log_record.event == "job_started":  # type: ignore[attr-defined]
            # ctime cannot be backdated, so touch events until mtime passes it.
            fs_clock_past(cached.stat().st_ctime_ns, events_path)
        handler.emit(log_record)
    handler.close()

    run = _run(db)
    applied = apply_events(db, run, parse_events(events_path.read_text()))
    db.commit()

    assert applied.schema_mismatch is None
    run = _reload(db, run)
    assert (run.jobs_finished, run.total_job_count) == (1, 2)
    assert run.rulegraph == {"nodes": ["a"]}
    assert run.error == _EXCEPTION_LINE
    solve, prepare = run.jobs
    assert solve.status == RunJobStatus.COMPLETED
    assert solve.cache == RunJobCache.HIT
    assert solve.reason == "Missing output files"
    assert solve.log_path == "logs/1.log"
    assert (solve.wall_seconds, solve.max_rss_mb, solve.io_out_mb) == (
        12.5,
        100.0,
        None,
    )
    assert prepare.status == RunJobStatus.FAILED
    assert prepare.traceback == _TRACEBACK
    assert prepare.error_message == f"{_EXCEPTION_LINE}\nError in rule prepare:"


def test_plugin_to_bundle_verdict_chain(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
    log_record.aux = {"external_jobid": 5346061}  # type: ignore[attr-defined]
    log_record.thread = 1
    handler.emit(log_record)
    handler.close()

    run, project, _session = failed_run_with_job(db, tmp_path, None)
    assert apply_events(db, run, parse_events(events_path.read_text())).failures == []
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
    assert settle_study_run(db, run).verdict == "transient"


CAUSE_CLASSES = [c.value for c in RunJobCauseClass]


def test_diagnosis_admits_every_cause_class() -> None:
    for cause_class in CAUSE_CLASSES:
        diagnosis = Diagnosis.model_validate(
            {
                "run_id": "r",
                "cause": "c",
                "cause_class": cause_class,
                "plain_summary": "s",
            }
        )
        assert diagnosis.cause_class == RunJobCauseClass(cause_class)


class TestUpstreamEdges:
    def test_edge_names_the_joining_path_sorted_and_without_self(self) -> None:
        jobs = [
            _edge_job(3, inputs=["b", "a", "own"], outputs=["own"]),
            _edge_job(2, outputs=["b"]),
            _edge_job(1, outputs=["a"]),
        ]
        assert upstream_edges(jobs)[3] == [(1, "a"), (2, "b")]
