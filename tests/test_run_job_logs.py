"""Unit tests for `services/runs/job_logs.py`.

`enrich_failed_jobs` runs against a dict-backed fake `ComputeBackend`
(workdir-relative path to file text) and unsaved `RunJob` rows, so neither a
database nor a real workdir is involved.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import RunJob, RunJobCauseClass, RunJobStatus
from pypsa_app.backend.observability.correlation import bound
from pypsa_app.backend.observability.logging import ContextFilter
from pypsa_app.backend.services.runs import job_logs
from pypsa_app.backend.services.runs.cause import cause_line, classify
from pypsa_app.backend.services.runs.compute import ComputeError
from pypsa_app.backend.services.runs.job_logs import (
    MAX_LOG_FILES,
    TAIL_BYTES,
    enrich_failed_jobs,
)
from pypsa_app.backend.services.runs.record import FailedJobLogs
from tests.helpers import evidence

if TYPE_CHECKING:
    from collections.abc import Iterator

WORKDIR = "/data/projects/p1"
GENERIC = "Error in rule solve:"


class _Files:
    """Just the `read_workdir_tail` slice of `ComputeBackend`."""

    def __init__(
        self,
        files: dict[str, str | Exception],
        job_logs: dict[str, list[str]] | None = None,
    ) -> None:
        self.files = files
        self.job_logs = job_logs or {}
        self.calls: list[tuple[str, str, int]] = []
        self.find_calls: list[str] = []

    def workdir_relative(self, workdir: str, path: str) -> str | None:
        if not path.startswith("/"):
            return path
        for prefix in (f"{workdir}/", "/scratch/me/pypsa-app/p1-0123abcd/"):
            if path.startswith(prefix):
                return path[len(prefix) :]
        return None

    def read_workdir_tail(self, workdir: str, path: str, limit: int) -> str | None:
        self.calls.append((workdir, path, limit))
        entry = self.files.get(path)
        if isinstance(entry, Exception):
            raise entry
        return entry

    def find_job_logs(self, workdir: str, external_jobid: str) -> list[str]:
        self.find_calls.append(external_jobid)
        return list(self.job_logs.get(external_jobid, []))


@pytest.fixture(autouse=True)
def _correlated_records(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """Stamp captured records with the bound ids, as the app's handlers do."""
    context_filter = ContextFilter()
    caplog.handler.addFilter(context_filter)
    yield
    caplog.handler.removeFilter(context_filter)


def _failure(
    *paths: str, traceback: str | None = None, external_jobid: str | None = None
) -> FailedJobLogs:
    job = RunJob(
        run_id=uuid.uuid4(),
        snakemake_job_id=1,
        rule="solve",
        status=RunJobStatus.FAILED,
        error_message=GENERIC,
        traceback=traceback,
    )
    return FailedJobLogs(job=job, log_paths=list(paths), external_jobid=external_jobid)


# The stdout of a Slurm job whose own DAG build failed (z3, 2026-10-12): the
# rule log stays empty, and Snakemake prints a frameless error block.
SCHEDULER_LOG = (
    "Building DAG of jobs...\n"
    "WorkflowError while get'ing https://zenodo.org/api/records/4767098\n"
    "WorkflowError:\n"
    "Failed to fetch Zenodo record metadata: HTTP 504 "
    "(https://zenodo.org/api/records/4767098)\n"
)
ZENODO_CAUSE = (
    "WorkflowError: Failed to fetch Zenodo record metadata: HTTP 504 "
    "(https://zenodo.org/api/records/4767098)"
)


def test_scheduler_log_is_read_when_the_rule_logs_name_no_cause() -> None:
    backend = _Files(
        {"logs/gas.log": "", "logs/slurm/smk-gas-5346061.out": SCHEDULER_LOG},
        job_logs={"5346061": ["logs/slurm/smk-gas-5346061.out"]},
    )
    failure = _failure("logs/gas.log", external_jobid="5346061")

    enrich_failed_jobs(backend, WORKDIR, [failure])

    assert backend.find_calls == ["5346061"]
    assert failure.job.error_message == f"{ZENODO_CAUSE}\n{GENERIC}"
    assert failure.job.traceback is not None
    assert "== tail of logs/gas.log (last" in failure.job.traceback
    assert (
        "== tail of logs/slurm/smk-gas-5346061.out (scheduler job 5346061, last"
        in failure.job.traceback
    )
    assert failure.job.traceback.endswith(SCHEDULER_LOG)


def test_scheduler_log_alone_carries_a_job_without_rule_logs() -> None:
    backend = _Files(
        {"logs/slurm/smk-gas-7.out": "slurmstepd: error: oom-kill event\n"},
        job_logs={"7": ["logs/slurm/smk-gas-7.out"]},
    )
    failure = _failure(external_jobid="7")

    enrich_failed_jobs(backend, WORKDIR, [failure])

    assert failure.job.error_message == f"slurmstepd: error: oom-kill event\n{GENERIC}"


def test_scheduler_log_is_not_consulted_once_a_rule_log_names_the_cause() -> None:
    backend = _Files(
        {"logs/a.log": "Traceback (most recent call last):\n  x\nKeyError: 'k'\n"},
        job_logs={"9": ["logs/slurm/smk-a-9.out"]},
    )
    failure = _failure("logs/a.log", external_jobid="9")

    enrich_failed_jobs(backend, WORKDIR, [failure])

    assert backend.find_calls == []
    assert failure.job.error_message == f"KeyError: 'k'\n{GENERIC}"


def test_a_local_job_has_no_scheduler_log_to_look_for() -> None:
    backend = _Files({"logs/a.log": ""})
    failure = _failure("logs/a.log")

    enrich_failed_jobs(backend, WORKDIR, [failure])

    assert backend.find_calls == []
    assert failure.job.error_message == GENERIC


def test_at_most_two_scheduler_logs_are_read() -> None:
    paths = [f"logs/slurm/{name}-3.out" for name in ("a", "b", "c")]
    backend = _Files(dict.fromkeys(paths, "noise\n"), job_logs={"3": paths})
    failure = _failure(external_jobid="3")

    enrich_failed_jobs(backend, WORKDIR, [failure])

    assert [path for _, path, _ in backend.calls] == paths[:2]


def test_sections_land_in_traceback_with_relative_headers() -> None:
    files = _Files({"logs/solve.log": "line a\nline b"})
    failure = _failure("logs/solve.log")

    enrich_failed_jobs(files, WORKDIR, [failure])  # type: ignore[arg-type]

    assert failure.job.traceback == (
        f"== tail of logs/solve.log (last {TAIL_BYTES} bytes) ==\nline a\nline b"
    )
    assert files.calls == [(WORKDIR, "logs/solve.log", TAIL_BYTES)]


def test_absolute_path_inside_the_workdir_is_relativized() -> None:
    files = _Files({"logs/solve.log": "boom"})
    failure = _failure(f"{WORKDIR}/logs/solve.log")

    enrich_failed_jobs(files, WORKDIR, [failure])  # type: ignore[arg-type]

    assert failure.job.traceback.startswith("== tail of logs/solve.log ")


def test_cluster_mirror_path_never_reaches_the_stored_text() -> None:
    files = _Files({"logs/solve.log": "boom"})
    failure = _failure("/scratch/me/pypsa-app/p1-0123abcd/logs/solve.log")

    enrich_failed_jobs(files, WORKDIR, [failure])  # type: ignore[arg-type]

    assert failure.job.traceback.startswith("== tail of logs/solve.log ")
    assert "/scratch" not in failure.job.traceback


def test_python_traceback_cause_leads_the_error_message() -> None:
    log = (
        "noise\nTraceback (most recent call last):\n"
        '  File "x.py", line 1, in <module>\n    boom()\n'
        "ValueError: infeasible model\n"
    )
    failure = _failure("logs/solve.log")

    enrich_failed_jobs(_Files({"logs/solve.log": log}), WORKDIR, [failure])  # type: ignore[arg-type]

    assert failure.job.error_message == f"ValueError: infeasible model\n{GENERIC}"


def test_slurm_oom_line_is_found_in_a_second_section() -> None:
    files = _Files(
        {
            "logs/solve.log": "nothing useful",
            "logs/slurm.out": "slurmstepd: error: Detected 1 oom_kill event\n",
        }
    )
    failure = _failure("logs/solve.log", "logs/slurm.out")

    enrich_failed_jobs(files, WORKDIR, [failure])  # type: ignore[arg-type]

    assert failure.job.error_message == (
        f"slurmstepd: error: Detected 1 oom_kill event\n{GENERIC}"
    )
    assert "== tail of logs/slurm.out" in failure.job.traceback


def test_unreadable_file_is_skipped_and_the_rest_kept() -> None:
    files = _Files({"logs/b.log": "kept"})
    failure = _failure("logs/a.log", "logs/b.log")

    enrich_failed_jobs(files, WORKDIR, [failure])  # type: ignore[arg-type]

    assert "logs/a.log" not in failure.job.traceback
    assert failure.job.traceback.endswith("kept")


def test_nothing_readable_leaves_traceback_none() -> None:
    failure = _failure("logs/a.log")

    enrich_failed_jobs(_Files({}), WORKDIR, [failure])  # type: ignore[arg-type]

    assert failure.job.traceback is None
    assert failure.job.error_message == GENERIC


def test_no_log_paths_means_no_fetch() -> None:
    files = _Files({})

    enrich_failed_jobs(files, WORKDIR, [_failure()])  # type: ignore[arg-type]

    assert files.calls == []


def test_traceback_already_set_is_not_refetched() -> None:
    files = _Files({"logs/a.log": "x"})
    failure = _failure("logs/a.log", traceback="kept")

    enrich_failed_jobs(files, WORKDIR, [failure])  # type: ignore[arg-type]

    assert files.calls == []
    assert failure.job.traceback == "kept"


def test_compute_error_logs_a_warning_and_stops_the_batch(
    caplog: pytest.LogCaptureFixture,
) -> None:
    files = _Files({"logs/a.log": ComputeError(503, "ssh down"), "logs/b.log": "x"})
    first, second = _failure("logs/a.log"), _failure("logs/b.log")

    with caplog.at_level(logging.WARNING), bound(run_id=first.job.run_id):
        enrich_failed_jobs(files, WORKDIR, [first, second])  # type: ignore[arg-type]

    assert first.job.traceback is None
    assert second.job.traceback is None
    assert [c[1] for c in files.calls] == ["logs/a.log"]
    assert any(
        r.levelname == "WARNING"
        and r.exc_info
        and getattr(r, "run_id", None) == str(first.job.run_id)
        for r in caplog.records
    )


def test_rows_enriched_before_a_compute_error_keep_their_values() -> None:
    files = _Files({"logs/a.log": "ok", "logs/b.log": ComputeError(503, "down")})
    first, second = _failure("logs/a.log"), _failure("logs/b.log")

    enrich_failed_jobs(files, WORKDIR, [first, second])  # type: ignore[arg-type]

    assert first.job.traceback is not None
    assert second.job.traceback is None


def test_more_than_the_cap_keeps_the_first_two_and_the_last() -> None:
    names = [f"logs/{i}.log" for i in range(5)]
    files = _Files({n: n for n in names})
    failure = _failure(*names)

    enrich_failed_jobs(files, WORKDIR, [failure])  # type: ignore[arg-type]

    assert MAX_LOG_FILES == 3
    assert [c[1] for c in files.calls] == [names[0], names[1], names[4]]


def test_budget_exceeded_stops_the_batch_and_warns(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _Files({"logs/a.log": "a", "logs/b.log": "b", "logs/c.log": "c"})
    failures = [_failure(f"logs/{n}.log") for n in "abc"]
    clock = iter([0.0, 1.0, 2.0, job_logs.ENRICH_BUDGET_SECONDS + 1, 1000.0, 1000.0])

    monkeypatch.setattr(job_logs.time, "monotonic", lambda: next(clock))
    with caplog.at_level(logging.WARNING), bound(run_id=failures[1].job.run_id):
        enrich_failed_jobs(files, WORKDIR, failures)  # type: ignore[arg-type]

    assert failures[0].job.traceback is not None
    assert failures[1].job.traceback is None
    assert failures[2].job.traceback is None
    assert [c[1] for c in files.calls] == ["logs/a.log"]
    assert any(
        r.levelname == "WARNING"
        and getattr(r, "run_id", None) == str(failures[1].job.run_id)
        and getattr(r, "skipped", None) == 2
        for r in caplog.records
    )


class TestCauseLine:
    def test_frameless_error_block_joins_its_message_line(self) -> None:
        assert cause_line(SCHEDULER_LOG) == ZENODO_CAUSE

    def test_frameless_error_with_an_inline_message(self) -> None:
        text = "Building DAG of jobs...\nMissingInputException: no such file\n"
        assert cause_line(text) == "MissingInputException: no such file"

    def test_a_traceback_still_wins_over_an_earlier_error_block(self) -> None:
        text = (
            "WorkflowError:\nearly\n"
            "Traceback (most recent call last):\n  File 'a'\nValueError: late\n"
        )
        assert cause_line(text) == "ValueError: late"

    def test_last_unindented_line_after_the_final_marker(self) -> None:
        text = (
            "Traceback (most recent call last):\n  File 'a'\nKeyError: 'old'\n"
            "Traceback (most recent call last):\n  File 'b'\nValueError: new\n"
        )
        assert cause_line(text) == "ValueError: new"

    def test_chained_exception_takes_the_last(self) -> None:
        text = (
            "Traceback (most recent call last):\n  File 'a'\nKeyError: 'k'\n\n"
            "During handling of the above exception, another exception occurred:\n\n"
            "Traceback (most recent call last):\n  File 'b'\nRuntimeError: wrapped\n"
        )
        assert cause_line(text) == "RuntimeError: wrapped"

    @pytest.mark.parametrize(
        "line",
        [
            "slurmstepd: error: Detected 1 oom-kill event",
            "Out of memory: killed process",
            "JOB 5 CANCELLED AT 2026-01-01 DUE TO TIME LIMIT",
            "slurmstepd: error: *** JOB 5 ON n1 CANCELLED AT 2026-01-01 ***",
        ],
    )
    def test_slurm_kill_patterns(self, line: str) -> None:
        assert cause_line(f"start\n{line}\nend") == line

    def test_nothing_recognisable(self) -> None:
        assert cause_line("all fine\nstill fine") is None


def test_os_error_logs_a_warning_and_stops_the_batch(
    caplog: pytest.LogCaptureFixture,
) -> None:
    files = _Files({"logs/a.log": PermissionError("denied"), "logs/b.log": "x"})
    first, second = _failure("logs/a.log"), _failure("logs/b.log")

    with caplog.at_level(logging.WARNING), bound(run_id=first.job.run_id):
        enrich_failed_jobs(files, WORKDIR, [first, second])  # type: ignore[arg-type]

    assert first.job.traceback is None
    assert second.job.traceback is None
    assert [c[1] for c in files.calls] == ["logs/a.log"]
    assert any(
        r.levelname == "WARNING"
        and r.exc_info
        and getattr(r, "run_id", None) == str(first.job.run_id)
        for r in caplog.records
    )


def test_budget_exceeded_mid_job_stops_before_the_next_file(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _Files({"logs/a.log": "a", "logs/b.log": "b"})
    failure = _failure("logs/a.log", "logs/b.log")
    clock = iter([0.0, 1.0, 2.0, job_logs.ENRICH_BUDGET_SECONDS + 1, 1000.0])

    monkeypatch.setattr(job_logs.time, "monotonic", lambda: next(clock))
    with caplog.at_level(logging.WARNING), bound(run_id=failure.job.run_id):
        enrich_failed_jobs(files, WORKDIR, [failure, _failure("logs/b.log")])  # type: ignore[arg-type]

    assert [c[1] for c in files.calls] == ["logs/a.log"]
    assert failure.job.traceback is not None
    assert "logs/b.log" not in failure.job.traceback
    assert any(
        r.levelname == "WARNING"
        and getattr(r, "run_id", None) == str(failure.job.run_id)
        for r in caplog.records
    )


def test_cause_line_finds_the_frameless_block() -> None:
    assert cause_line(evidence.SCHEDULER_LOG_ZENODO_504) == evidence.ZENODO_CAUSE


def test_cause_line_returns_an_inline_frameless_error() -> None:
    text = "start\nMissingInputException: no such file\n"
    assert cause_line(text) == "MissingInputException: no such file"


def test_cause_line_traceback_wins_over_earlier_frameless_block() -> None:
    text = (
        "WorkflowError:\nearly problem\n"
        "Traceback (most recent call last):\n"
        '  File "x.py", line 1\n'
        "ValueError: later\n"
    )
    assert cause_line(text) == "ValueError: later"


def test_recovered_retry_line_does_not_hide_a_solver_failure() -> None:
    tail = (
        "WARNING urllib3: Retrying (github.com) after 'Read timed out'\n"
        "Downloading https://zenodo.org/records/512 done\n"
        + evidence.RULE_LOG_SOLVER_INFEASIBLE
    )
    result = classify(exception=None, traceback=None, tails=[tail], verdict=None)

    assert result.cause_class == RunJobCauseClass.SOLVER


def test_transient_rule_tests_only_the_cause_line_when_there_is_one() -> None:
    tail = "Read timed out: github.com 503\n" + evidence.RULE_LOG_SOLVER_INFEASIBLE
    result = classify(
        exception="ValueError: Optimization failed: infeasible",
        traceback=None,
        tails=[tail],
        verdict=None,
    )

    assert result.cause_class == RunJobCauseClass.SOLVER


def test_zenodo_cause_line_is_external_transient() -> None:
    result = classify(
        exception=None,
        traceback=None,
        tails=[evidence.SCHEDULER_LOG_ZENODO_504],
        verdict=None,
    )

    assert result.cause_class == RunJobCauseClass.EXTERNAL_TRANSIENT


def test_scraped_oom_tail_sets_the_cause_class() -> None:
    files = _Files({"logs/slurm.out": evidence.RULE_LOG_OOM})
    failure = _failure("logs/slurm.out")

    enrich_failed_jobs(files, WORKDIR, [failure])  # type: ignore[arg-type]

    assert failure.job.cause_class == RunJobCauseClass.RESOURCE_KILL


def test_nothing_readable_leaves_cause_class_unset() -> None:
    failure = _failure("logs/missing.log")

    enrich_failed_jobs(_Files({}), WORKDIR, [failure])  # type: ignore[arg-type]

    assert failure.job.cause_class is None
