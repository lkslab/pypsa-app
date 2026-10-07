"""The failed-jobs summary a failed run's monitor event and status carry.

Driven with transient ORM rows: a registered project (``path`` set) is its
own workdir, so the log fallback reads straight from ``tmp_path``.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from pypsa_app.backend.models import Project, Run, RunJob, RunJobStatus
from pypsa_app.backend.services.runs.failures import (
    failed_jobs_block,
    innermost_frame,
    status_failed_jobs,
)

if TYPE_CHECKING:
    from pathlib import Path

_TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "/env/snakemake/executors/local.py", line 420, in run\n'
    "    self.cache.fetch(job)\n"
    '  File "/env/snakemake/caching/local.py", line 118, in fetch\n'
    "    os.symlink(cachefile, outputfile)\n"
    "FileExistsError: [Errno 17] File exists: 'base.nc'"
)
_EXCEPTION = "FileExistsError: [Errno 17] File exists: 'base.nc'"


def _job(
    jobid: int,
    rule: str = "base_network",
    *,
    traceback: str | None = _TRACEBACK,
    wildcards: dict | None = None,
    log_path: str | None = None,
    minute: int = 0,
) -> RunJob:
    return RunJob(
        snakemake_job_id=jobid,
        rule=rule,
        status=RunJobStatus.FAILED,
        traceback=traceback,
        wildcards=wildcards,
        log_path=log_path,
        finished_at=datetime(2025, 1, 1, 10, minute),  # noqa: DTZ001
    )


def _project(tmp_path: Path) -> Project:
    return Project(name="p", path=str(tmp_path))


class TestInnermostFrame:
    def test_last_frame_wins(self) -> None:
        assert innermost_frame(_TRACEBACK) == "/env/snakemake/caching/local.py:118"

    def test_format_error_header_without_frames(self) -> None:
        text = 'WorkflowError in file "/w/Snakefile", line 3:\nbad config'
        assert innermost_frame(text) == "/w/Snakefile:3"

    def test_no_frame(self) -> None:
        assert innermost_frame("ValueError: bad") is None


def _enriched(cause: str) -> str:
    return (
        "== tail of logs/a.log (last 4096 bytes) ==\nsome output\n"
        f"== tail of logs/b.log (last 4096 bytes) ==\n{cause}"
    )


class TestFailedJobsBlock:
    def test_one_line_per_job_with_wildcards_and_frame(self, tmp_path: Path) -> None:
        block = failed_jobs_block(
            _project(tmp_path),
            [_job(4, "solve", wildcards={"clusters": 37, "opts": "3H"})],
        )
        assert block == (
            "Failed jobs:\n"
            f"- solve[clusters=37,opts=3H] (jobid 4): {_EXCEPTION}"
            " @ /env/snakemake/caching/local.py:118"
        )

    def test_frame_omitted_when_none_parses(self, tmp_path: Path) -> None:
        block = failed_jobs_block(
            _project(tmp_path), [_job(4, traceback="ValueError: bad")]
        )
        assert block == "Failed jobs:\n- base_network (jobid 4): ValueError: bad"

    def test_identical_exceptions_group_into_one_line(self, tmp_path: Path) -> None:
        jobs = [_job(1, "rule_a"), _job(2, "rule_b"), _job(3, "rule_c")]
        block = failed_jobs_block(_project(tmp_path), jobs)
        assert block is not None
        lines = block.splitlines()
        assert len(lines) == 2
        assert lines[1].startswith(f"- rule_a (jobid 1): {_EXCEPTION}")
        assert lines[1].endswith("(3 jobs: rule_a, rule_b, rule_c)")

    def test_enriched_rows_sharing_a_cause_group(self, tmp_path: Path) -> None:
        cause = "slurmstepd: error: Detected 1 oom_kill event"
        jobs = [
            _job(1, "rule_a", traceback=_enriched(cause)),
            _job(2, "rule_b", traceback=_enriched(cause)),
        ]
        block = failed_jobs_block(_project(tmp_path), jobs)
        assert block == (
            f"Failed jobs:\n- rule_a (jobid 1): {cause} (2 jobs: rule_a, rule_b)"
        )

    def test_enriched_row_shows_cause_not_header(self, tmp_path: Path) -> None:
        block = failed_jobs_block(
            _project(tmp_path),
            [
                _job(
                    1,
                    traceback=_enriched(
                        "Traceback (most recent call last):\nValueError: bad input"
                    ),
                )
            ],
        )
        assert block is not None
        assert "ValueError: bad input" in block
        assert "== tail of" not in block

    def test_enriched_row_without_cause_is_unexplained(self, tmp_path: Path) -> None:
        block = failed_jobs_block(
            _project(tmp_path), [_job(1, traceback=_enriched("all fine"))]
        )
        assert block == "Failed jobs:\n- base_network (jobid 1): no exception captured"

    def test_caps_at_five_lines_then_counts_the_rest(self, tmp_path: Path) -> None:
        jobs = [
            _job(n, f"rule_{n}", traceback=f"Traceback\nValueError: {n}")
            for n in range(8)
        ]
        block = failed_jobs_block(_project(tmp_path), jobs)
        assert block is not None
        lines = block.splitlines()
        assert len(lines) == 1 + 5 + 1
        assert lines[-1] == "+3 more failed jobs"

    def test_job_without_exception_shows_its_log_tail(self, tmp_path: Path) -> None:
        log = tmp_path / "logs" / "solve.log"
        log.parent.mkdir()
        log.write_text("".join(f"line {n}\n" for n in range(30)) + "exit 1: solver\n")
        block = failed_jobs_block(
            _project(tmp_path),
            [_job(4, "solve", traceback=None, log_path="logs/solve.log")],
        )
        assert block is not None
        assert "- solve (jobid 4): no exception captured" in block
        assert "tail of logs/solve.log:" in block
        assert "    exit 1: solver" in block
        assert "line 20" not in block
        assert "line 21" in block

    def test_missing_log_file_is_skipped(self, tmp_path: Path) -> None:
        block = failed_jobs_block(
            _project(tmp_path),
            [_job(4, "solve", traceback=None, log_path="logs/gone.log")],
        )
        assert block == "Failed jobs:\n- solve (jobid 4): no exception captured"

    def test_no_jobs_renders_nothing(self, tmp_path: Path) -> None:
        assert failed_jobs_block(_project(tmp_path), []) is None


class TestStatusFailedJobs:
    def test_every_failed_job_earliest_first(self) -> None:
        run = Run(
            jobs=[
                _job(2, "late", minute=5, log_path="logs/late.log"),
                _job(1, "early", minute=1),
                RunJob(snakemake_job_id=3, rule="ok", status=RunJobStatus.COMPLETED),
            ]
        )
        failures = status_failed_jobs(run)
        assert [f.snakemake_job_id for f in failures] == [1, 2]
        assert failures[0].traceback == _TRACEBACK
        assert failures[1].log_path == "logs/late.log"

    def test_caps_count_and_traceback_size(self) -> None:
        huge = "x" * 20_000 + "\nValueError: end"
        run = Run(jobs=[_job(n, traceback=huge) for n in range(30)])
        failures = status_failed_jobs(run)
        assert len(failures) == 20
        assert all(len(f.traceback or "") == 16000 for f in failures)
        assert failures[0].traceback is not None
        assert failures[0].traceback.endswith("ValueError: end")

    def test_keeps_a_12_kib_enriched_traceback_intact(self) -> None:
        text = "".join(
            f"== tail of logs/{n}.log (last 4096 bytes) ==\n" + "y" * 4000 + "\n"
            for n in range(3)
        )
        assert len(text) > 12_000
        run = Run(jobs=[_job(1, traceback=text)])
        assert status_failed_jobs(run)[0].traceback == text
