"""Nightly runs each suite as its own job, so one red suite never hides another.

`slow`, `scale` and `bench` share nothing but the schedule: no job needs
another, each has its own timeout, and the benchmark artifact uploads whenever
the bench job ran. One concurrency group queues a second trigger instead of
overlapping it, and a manual dispatch picks a single suite through `suite`.
"""

from __future__ import annotations

from typing import Any

import pytest
import yaml

from tests.structure.walker import REPO_ROOT

WORKFLOW = REPO_ROOT / ".github" / "workflows" / "nightly.yaml"
JOBS = {"slow", "scale", "bench"}


@pytest.fixture(scope="module")
def workflow() -> dict[Any, Any]:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_one_job_per_suite(workflow: dict[Any, Any]) -> None:
    assert set(workflow["jobs"]) == JOBS


def test_jobs_are_independent(workflow: dict[Any, Any]) -> None:
    assert [name for name, job in workflow["jobs"].items() if "needs" in job] == []


def test_each_job_has_its_own_timeout(workflow: dict[Any, Any]) -> None:
    timeouts = {
        name: job.get("timeout-minutes") for name, job in workflow["jobs"].items()
    }
    assert all(isinstance(minutes, int) for minutes in timeouts.values()), timeouts


def test_runs_queue_instead_of_cancelling(workflow: dict[Any, Any]) -> None:
    concurrency = workflow["concurrency"]
    assert concurrency["group"]
    assert not concurrency.get("cancel-in-progress", False)


def test_benchmark_artifact_uploads_always(workflow: dict[Any, Any]) -> None:
    uploads = [
        (name, step)
        for name, job in workflow["jobs"].items()
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/upload-artifact@")
    ]
    assert [name for name, _ in uploads] == ["bench"]
    assert "always()" in uploads[0][1]["if"]


def test_dispatch_picks_a_suite(workflow: dict[Any, Any]) -> None:
    triggers = workflow.get("on", workflow.get(True))
    suite = triggers["workflow_dispatch"]["inputs"]["suite"]
    assert suite["type"] == "choice"
    assert suite["options"] == ["all", "slow", "scale", "bench"]
    assert suite["default"] == "all"


@pytest.mark.parametrize("name", sorted(JOBS))
def test_job_runs_on_schedule_all_or_its_name(
    workflow: dict[Any, Any], name: str
) -> None:
    condition = workflow["jobs"][name]["if"]
    assert "schedule" in condition
    assert "'all'" in condition
    assert f"'{name}'" in condition
