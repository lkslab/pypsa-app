"""Checks gates the merge queue through a fixed set of check names.

The ruleset lists `REQUIRED` by check name, so renaming a job or letting one
vanish from the merge queue breaks merging. The pytest suite is sharded behind
a fan-in job so the required name `Pytest` survives a change of shard count.
A push to main re-runs only the image build path.
"""

from __future__ import annotations

from typing import Any

import pytest
import yaml

from tests.structure.walker import REPO_ROOT

WORKFLOWS = REPO_ROOT / ".github" / "workflows"
CHECKS = WORKFLOWS / "checks.yaml"
RELEASE = WORKFLOWS / "release-docker.yaml"

# Job id -> the check name the ruleset lists. `integration` renders its matrix
# stack, and `fakellm` is the one leg every event runs.
REQUIRED = {
    "lint": "Pre-commit + Mypy",
    "compose": "Compose config",
    "frontend": "Frontend",
    "testbench": "Testbench",
    "pytest": "Pytest",
    "kvm": "Sandbox (KVM)",
    "integration": "Integration (fakellm)",
}
# Jobs that skip a push to main, because the merge queue ran them on that SHA.
PR_TIER = {"lint", "compose", "frontend", "testbench", "pytest", "pytest-shard", "kvm"}


def _load(path: Any) -> dict[Any, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def workflow() -> dict[Any, Any]:
    return _load(CHECKS)


@pytest.fixture(scope="module")
def release() -> dict[Any, Any]:
    return _load(RELEASE)


def _needs(job: dict[Any, Any]) -> set[str]:
    needs = job.get("needs", [])
    return {needs} if isinstance(needs, str) else set(needs)


def _push_only(job: dict[Any, Any]) -> bool:
    return "== 'push'" in str(job.get("if", ""))


def test_every_pr_job_is_required_or_feeds_a_required_job(
    workflow: dict[Any, Any],
) -> None:
    jobs = workflow["jobs"]
    needed = set().union(*(_needs(jobs[name]) for name in REQUIRED))
    orphans = [
        name
        for name, job in jobs.items()
        if not _push_only(job) and name not in REQUIRED and name not in needed
    ]
    assert orphans == []


def test_required_names_match_the_jobs(workflow: dict[Any, Any]) -> None:
    jobs = workflow["jobs"]
    names = {name: jobs[name]["name"] for name in REQUIRED}
    names["integration"] = names["integration"].replace(
        "${{ matrix.stack }}", "fakellm"
    )
    assert names == REQUIRED


def test_pytest_fans_in_over_the_shards(workflow: dict[Any, Any]) -> None:
    jobs = workflow["jobs"]
    assert _needs(jobs["pytest"]) == {"pytest-shard"}
    assert "always()" in jobs["pytest"]["if"]
    shard = jobs["pytest-shard"]
    assert shard["strategy"]["matrix"]["shard"] == [1, 2, 3, 4]
    assert shard["strategy"]["fail-fast"] is False
    assert shard["timeout-minutes"] == 30


def test_push_images_follow_integration(workflow: dict[Any, Any]) -> None:
    job = workflow["jobs"]["push-images"]
    assert _needs(job) == {"integration"}
    assert "github.event_name == 'push'" in job["if"]
    assert job["permissions"] == {"contents": "read", "packages": "write"}


def _steps_using(job: dict[Any, Any], action: str) -> list[dict[Any, Any]]:
    return [s for s in job["steps"] if str(s.get("uses", "")).startswith(action + "@")]


def test_push_images_publish_attestations(workflow: dict[Any, Any]) -> None:
    builds = _steps_using(workflow["jobs"]["push-images"], "docker/build-push-action")
    assert len(builds) == 3
    for step in builds:
        assert step["with"]["provenance"] == "mode=max", step["name"]
        assert step["with"]["sbom"] is True, step["name"]


def test_only_the_tip_of_main_moves_the_main_tag(workflow: dict[Any, Any]) -> None:
    # An older push run can finish integration after a newer one and must not move
    # `main` back.
    steps = workflow["jobs"]["push-images"]["steps"]
    ids = [s.get("id") for s in steps]
    metas = _steps_using(workflow["jobs"]["push-images"], "docker/metadata-action")
    assert "tip" in ids
    assert ids.index("tip") < min(steps.index(m) for m in metas)
    tip = steps[ids.index("tip")]
    assert "git ls-remote origin refs/heads/main" in tip["run"]
    assert "GITHUB_SHA" in tip["run"]
    assert len(metas) == 3
    for step in metas:
        tags = step["with"]["tags"]
        assert (
            "type=raw,value=main,enable=${{ steps.tip.outputs.latest == 'true' }}"
            in tags
        )
        assert "type=sha,prefix=" in tags
        assert "type=raw,value=main\n" not in tags


def test_a_push_to_main_is_never_cancelled(workflow: dict[Any, Any]) -> None:
    # A later merge must not cancel or replace an earlier push run before it
    # publishes that commit's image, so each push gets a group of its own.
    group = workflow["concurrency"]["group"]
    assert "github.event_name == 'push' && github.sha" in group


def test_pr_tier_jobs_skip_a_push(workflow: dict[Any, Any]) -> None:
    missing = [
        name
        for name in sorted(PR_TIER)
        if "github.event_name != 'push'" not in str(workflow["jobs"][name].get("if"))
    ]
    assert missing == []


@pytest.mark.parametrize("path", [CHECKS, RELEASE], ids=lambda p: p.name)
def test_no_stale_registry_or_runner_references(path: Any) -> None:
    text = path.read_text(encoding="utf-8")
    assert "ghcr.io/lkslab" not in text
    assert "blacksmith" not in text.lower()


def test_release_runs_on_tags_and_dispatch_only(release: dict[Any, Any]) -> None:
    triggers = release.get("on", release.get(True))
    assert set(triggers) == {"push", "workflow_dispatch"}
    assert triggers["push"] == {"tags": ["v*"]}
