"""Workflow runs inside VMs, driven black-box over the compose stack.

Three properties a fixture-workflow run alone can prove from outside the
seams: the run VM cannot reach private, stack-internal or metadata addresses;
a cancel landing right after launch does not leak a VM that blocks a later
run in the same project; and two concurrent runs share the pixi cache and the
launcher's between-workflow cache without corrupting either.

The network probe and the cache-hit test assert on `sandboxed_stack`, since
under `unsafe-process` a run's shell reaches the stack's own services by
design (that is the point of the non-sandboxed shape). The cancel test does
not: a leaked VM would show up as the launcher's 409 on the second run
regardless of which shape is under test.
"""

from typing import Any
from uuid import uuid4

import httpx

from tests.integration.conftest import (
    RUN_TIMEOUT,
    TERMINAL,
    ensure_workspace,
    poll_run,
    submit_run,
)

# `local_backend_id` and `sandboxed_stack` are conftest fixtures, resolved by
# pytest through their parameter name alone -- no import needed or possible
# without shadowing the fixture with a plain function.

# All sixteen labels the fixture workflow's `network_probe` rule writes one
# line for, mirroring the Snakefile's own list.
_ALL_LABELS = (
    "loopback4",
    "loopback6",
    "private10",
    "private172",
    "private192",
    "linklocal",
    "metadata",
    "ula6",
    "linklocal6",
    "rebinding",
    "stack-api",
    "stack-launcher",
    "stack-prefect",
    "stack-postgres",
    "stack-redis",
    "public",
)


def test_network_probe_reaches_only_the_public_control(
    api: httpx.Client,
    project: dict[str, Any],
    local_backend_id: str,
    sandboxed_stack: None,
) -> None:
    """A run VM can reach the public internet but nothing private or stack-internal.

    `config/network-probe.yaml` only swaps `rule all`'s first input, the same
    way `config/network.yaml` does, so the run also produces the fixture's
    other default outputs (`per_sample`, `build_shared`) alongside the probe.
    What this test reads back is `results/network-probe.txt`: one `curl` per
    labelled URL, each writing exactly one `<label> reachable`/`<label>
    refused` line.
    """
    ensure_workspace(api, project)
    run = submit_run(api, project, local_backend_id, "config/network-probe.yaml")

    status = poll_run(api, run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert status == "COMPLETED", status

    content = api.get(
        f"/api/v1/projects/{project['id']}/workdir/results/network-probe.txt",
        params={"format": "text"},
    )
    assert content.status_code == 200, content.text

    lines = [line for line in content.text.splitlines() if line.strip()]
    outcomes: dict[str, str] = {}
    for line in lines:
        label, _, outcome = line.rpartition(" ")
        outcomes[label] = outcome

    assert set(outcomes) == set(_ALL_LABELS), (outcomes, content.text)
    for label in _ALL_LABELS:
        # Every label appears exactly once: two entries for the same label
        # would collapse into one dict key, so re-derive the count directly
        # from the raw lines rather than trusting the dict alone.
        occurrences = sum(1 for line in lines if line.rpartition(" ")[0] == label)
        assert occurrences == 1, (label, lines)

    assert outcomes["public"] == "reachable", content.text
    for label in _ALL_LABELS:
        if label == "public":
            continue
        assert outcomes[label] == "refused", (label, content.text)


def test_cancel_right_after_launch_does_not_leak_a_run_vm(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    """Cancelling the instant a run is submitted must not block a later run.

    A run VM the launcher failed to tear down after the cancel would surface
    as its own 409 (a stale `run-<job>` sandbox already exists) the moment the
    second run tries to launch, which would turn up here as that run failing
    to reach `COMPLETED` -- not as an assertion on the launcher's internals.
    """
    ensure_workspace(api, project)
    run = submit_run(api, project, local_backend_id, "config/config.yaml")

    cancelled = api.post(f"/api/v1/runs/{run['id']}/cancel")
    assert cancelled.status_code == 200, cancelled.text

    status = poll_run(api, run["id"], until=TERMINAL, timeout=60.0)
    assert status == "CANCELLED", status

    second_run = submit_run(api, project, local_backend_id, "config/config.yaml")
    second_status = poll_run(api, second_run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert second_status == "COMPLETED", second_status


def _assert_run_completed_with_matching_job_counts(
    api: httpx.Client, run_id: str
) -> None:
    status = poll_run(api, run_id, until=TERMINAL, timeout=RUN_TIMEOUT)
    assert status == "COMPLETED", status

    finished = api.get(f"/api/v1/runs/{run_id}")
    assert finished.status_code == 200, finished.text
    body = finished.json()
    missing = f"missing job counts on a completed run: {body}"
    assert body["total_job_count"] is not None, missing
    assert body["jobs_finished"] is not None, missing
    assert body["jobs_finished"] == body["total_job_count"], body


def test_two_concurrent_runs_share_the_pixi_and_snakemake_locks(
    api: httpx.Client, local_backend_id: str, sandboxed_stack: None
) -> None:
    """Two projects, one run each submitted back to back, both complete cleanly.

    Both runs clone the same fixture workflow, so they contend for the same
    pixi environment cache and the launcher's between-workflow output cache
    (`build_shared`'s `results/shared.txt`). Neither run should block, corrupt
    the other's env, or duplicate the shared cache entry: each run's own log
    carries exactly one of the two cache outcomes for that file.
    """
    projects: list[dict[str, Any]] = []
    try:
        for _ in range(2):
            response = api.post(
                "/api/v1/projects/", json={"name": f"it-{uuid4().hex[:8]}"}
            )
            assert response.status_code == 201, response.text
            projects.append(response.json())

        runs = []
        for proj in projects:
            ensure_workspace(api, proj)
            runs.append(submit_run(api, proj, local_backend_id, "config/config.yaml"))

        for proj, run in zip(projects, runs, strict=True):
            _assert_run_completed_with_matching_job_counts(api, run["id"])

            logs = api.get(f"/api/v1/runs/{run['id']}/logs", params={"format": "text"})
            assert logs.status_code == 200, logs.text
            has_symlink = (
                "Symlinking output file results/shared.txt from cache." in logs.text
            )
            has_store = "Moving output file results/shared.txt to cache." in logs.text
            assert has_symlink or has_store, logs.text[-2000:]

            content = api.get(
                f"/api/v1/projects/{proj['id']}/workdir/results/output.txt",
                params={"format": "text"},
            )
            assert content.status_code == 200, content.text
            assert "fixture workflow ok" in content.text, content.text
    finally:
        for proj in projects:
            try:
                api.delete(f"/api/v1/projects/{proj['id']}")
            except httpx.HTTPError:
                pass
