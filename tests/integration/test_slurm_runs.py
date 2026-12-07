"""The slurm-ssh backend end to end, against the fixture Slurm cluster.

These drive the `slurm` compute backend (the `slurm` service of
`compose/compose.slurm.yaml`, run with `STACK=slurm make test-integration`)
rather than `local`, so a green run here proves the whole slurm-ssh chain:
the materialise step before the run, `sbatch` submission through the executor
plugin, remote console/event tailing back over ssh, and the proposal the
cluster delivers to the hub's bucket, including after a cancel. The fixture
reaches the api and Garage by their compose service names.
"""

import re
from typing import Any

import httpx
import pytest

from tests.integration.helpers import (
    POLL_INTERVAL,
    RUN_TIMEOUT,
    TERMINAL,
    TOOL_TIMEOUT,
    assert_stored_in_tier,
    cache_outcome,
    create_session,
    ensure_workflow,
    poll_run,
    rule_cached_count,
    run_jobs,
    run_turn,
    service_shell,
    submit_run,
    tool_result,
)
from tests.support.waiting import wait_for

# `slurm_backend_id` is a conftest fixture, resolved by pytest through its
# parameter name alone, no import needed or possible without shadowing it.

pytestmark = pytest.mark.slurm


# The shared env store lives under remote_root (compose/backends.slurm.yaml).
_ENV_LINE_RE = re.compile(
    r"^\[pypsa-app\] environment (/scratch/pypsa-app/envs/[0-9a-f]+)$", re.MULTILINE
)


# The cluster's cache tier root under remote_root (compose/backends.slurm.yaml).
_REMOTE_ROOT = "/scratch/pypsa-app"
_TIER_ROOT = f"{_REMOTE_ROOT}/.cache"
_CACHED_OUTPUTS = ["results/shared.txt", "results/shared-run/nested/shared.txt"]


def _mirror(project: dict[str, Any]) -> str:
    """The project's workdir mirror on the cluster, `<remote_root>/<id>-<digest>`."""
    found = service_shell(
        "slurm", 'ls -d "$1"/"$2"-*', _REMOTE_ROOT, str(project["id"])
    ).split()
    assert len(found) == 1, found
    return found[0]


def _current_snapshot(api: httpx.Client, project: dict[str, Any]) -> dict[str, Any]:
    """The project's current snapshot as the store API answers it."""
    response = api.get(f"/api/v1/store/projects/{project['id']}/snapshots/current")
    assert response.status_code == 200, response.text
    return dict(response.json())


def _wait_snapshot_of_run(
    api: httpx.Client, project: dict[str, Any], run_id: str
) -> dict[str, Any]:
    """The current snapshot once it names `run_id`, with `cause: run`."""

    def landed() -> dict[str, Any] | None:
        snapshot = _current_snapshot(api, project)
        return snapshot if snapshot["run_id"] == run_id else None

    snapshot = wait_for(
        landed,
        timeout=120.0,
        interval=POLL_INTERVAL,
        message=lambda: f"no current snapshot names run {run_id}",
    )
    assert snapshot["cause"] == "run", snapshot
    return snapshot


def _environment_line(log: str) -> str:
    """The run's `[pypsa-app] environment <remote_root>/envs/<hash>` line."""
    found = _ENV_LINE_RE.search(log)
    assert found, log[-2000:]
    return found.group(0)


def test_round_trip_and_rerun_are_both_clean(
    api: httpx.Client, project: dict[str, Any], slurm_backend_id: str
) -> None:
    """A full run completes with matching job counts, and a rerun is a no-op.

    `results/network.nc` is not asserted here: `config/config.yaml` carries no
    `target` override, so `rule all`'s default input list never reaches
    `make_network`, only `config/network.yaml`'s target override does. The
    second submission reuses the same config on the same project, so
    Snakemake finds every output already present and does nothing; its own
    "Nothing to be done" message in the log is the proof, and since a no-op
    run emits no progress events there is no job-count assertion on it.

    The rerun is a no-op only if the push kept the never-pulled `benchmarks/`.
    """
    ensure_workflow(api, project)
    run = submit_run(api, project, slurm_backend_id, "config/config.yaml")
    status = poll_run(api, run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    if status != "COMPLETED":
        got = api.get(f"/api/v1/runs/{run['id']}").json()
        log = api.get(f"/api/v1/runs/{run['id']}/logs", params={"format": "text"})
        pytest.fail(f"{status}: {got.get('status_reason')}\n{log.text[-3000:]}")

    finished = api.get(f"/api/v1/runs/{run['id']}")
    assert finished.status_code == 200, finished.text
    body = finished.json()

    assert body["published"] is True, body

    # The cluster proposed the run's tree itself, so the hub's current version
    # carries the run id, and its rows include the run's outputs.
    snapshot = _wait_snapshot_of_run(api, project, run["id"])
    snapshot_paths = {f["path"] for f in snapshot["files"]}
    assert "results/output.txt" in snapshot_paths, sorted(snapshot_paths)[:50]

    first_logs = api.get(f"/api/v1/runs/{run['id']}/logs", params={"format": "text"})
    assert first_logs.status_code == 200, first_logs.text
    env_line = _environment_line(first_logs.text)

    missing = f"missing job counts on a completed run: {body}"
    assert body["total_job_count"] is not None, missing
    assert body["jobs_finished"] is not None, missing
    assert body["total_job_count"] == body["jobs_finished"] >= 1, body

    listing = api.get(
        f"/api/v1/projects/{project['id']}/workdir", params={"path": "results"}
    )
    assert listing.status_code == 200, listing.text
    paths = [entry["path"] for entry in listing.json()["entries"]]
    assert "results/output.txt" in paths, paths
    assert "results/samples" in paths, paths

    root_listing = api.get(f"/api/v1/projects/{project['id']}/workdir")
    assert root_listing.status_code == 200, root_listing.text
    root_paths = [entry["path"] for entry in root_listing.json()["entries"]]
    assert "results" in root_paths, root_paths
    assert "logs" in root_paths, root_paths

    # The listing is one level deep, so the samples themselves need their own
    # directory's listing rather than turning up under "results" directly.
    samples_listing = api.get(
        f"/api/v1/projects/{project['id']}/workdir",
        params={"path": "results/samples"},
    )
    assert samples_listing.status_code == 200, samples_listing.text
    sample_paths = [entry["path"] for entry in samples_listing.json()["entries"]]
    assert "results/samples/a.txt" in sample_paths, sample_paths
    assert "results/samples/b.txt" in sample_paths, sample_paths

    content = api.get(
        f"/api/v1/projects/{project['id']}/workdir/results/output.txt",
        params={"format": "text"},
    )
    assert content.status_code == 200, content.text
    assert "fixture workflow ok" in content.text, content.text

    # Opening a result file through the API returns its bytes, fetched from the
    # bucket when the hub holds the row lazily.
    raw = api.get(f"/api/v1/projects/{project['id']}/workdir/results/output.txt")
    assert raw.status_code == 200, raw.text
    assert b"fixture workflow ok" in raw.content, raw.content[:200]

    # The run's console shows the site step, and it never collected.
    assert "materialise" in first_logs.text, first_logs.text[-2000:]
    assert "deliver" in first_logs.text, first_logs.text[-2000:]

    # Two per_sample jobs COMPLETED proves the backend's per-job events
    # reached run_jobs over the remote console/event tail, not only the run's
    # own terminal status.
    jobs = api.get(f"/api/v1/runs/{run['id']}/jobs")
    assert jobs.status_code == 200, jobs.text
    jobs_body = jobs.json()
    per_sample_jobs = [j for j in jobs_body["jobs"] if j["rule"] == "per_sample"]
    assert len(per_sample_jobs) == 2, jobs_body
    for job in per_sample_jobs:
        assert job["status"] == "COMPLETED", job

    second_run = submit_run(api, project, slurm_backend_id, "config/config.yaml")
    second_status = poll_run(api, second_run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert second_status == "COMPLETED", second_status

    logs = api.get(f"/api/v1/runs/{second_run['id']}/logs", params={"format": "text"})
    assert logs.status_code == 200, logs.text
    # Nothing to be done also proves the kept benchmarks/ and .snakemake/
    # survived the second push's --delete.
    assert "Nothing to be done" in logs.text, logs.text[-2000:]
    # The same lockfile resolves to the same shared environment on the rerun.
    assert _environment_line(logs.text) == env_line, logs.text[-2000:]


def test_a_second_project_of_the_same_workflow_shares_the_environment(
    api: httpx.Client, project: dict[str, Any], slurm_backend_id: str
) -> None:
    """The env store is keyed by lockfile content, so a second project reuses it."""
    ensure_workflow(api, project)
    first = submit_run(api, project, slurm_backend_id, "config/config.yaml")
    assert poll_run(api, first["id"], until=TERMINAL, timeout=RUN_TIMEOUT) == (
        "COMPLETED"
    )
    first_logs = api.get(f"/api/v1/runs/{first['id']}/logs", params={"format": "text"})
    env_line = _environment_line(first_logs.text)

    created = api.post("/api/v1/projects/", json={"name": f"{project['name']}-second"})
    assert created.status_code == 201, created.text
    second_project = created.json()
    try:
        ensure_workflow(api, second_project)
        second = submit_run(api, second_project, slurm_backend_id, "config/config.yaml")
        status = poll_run(api, second["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
        assert status == "COMPLETED", status
        logs = api.get(f"/api/v1/runs/{second['id']}/logs", params={"format": "text"})
        assert _environment_line(logs.text) == env_line, logs.text[-2000:]
    finally:
        api.delete(f"/api/v1/projects/{second_project['id']}")


def test_failed_job_carries_the_rule_log_tail_from_the_cluster(
    api: httpx.Client, project: dict[str, Any], slurm_backend_id: str
) -> None:
    """A failed shell rule's row holds the log tail read off the cluster."""
    ensure_workflow(api, project)
    run = submit_run(api, project, slurm_backend_id, "config/fail.yaml")
    status = poll_run(api, run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert status == "FAILED", status

    failed_job = api.get(f"/api/v1/runs/{run['id']}").json()["failed_job"]
    assert failed_job is not None, failed_job
    assert failed_job["rule"] == "write_output", failed_job
    traceback = failed_job["traceback"] or ""
    assert "== tail of logs/write_output.log" in traceback, failed_job
    assert "fixture workflow: failing on purpose" in traceback, failed_job
    # The slurm `.out` is a second section, only its presence is asserted.
    assert traceback.count("== tail of ") >= 2, traceback
    # Stored text never carries a cluster-absolute path.
    for line in traceback.splitlines():
        if line.startswith("== tail of "):
            assert not line.removeprefix("== tail of ").startswith("/"), line


def test_missing_profile_fails_the_run_naming_the_path(
    api: httpx.Client, project: dict[str, Any], slurm_noprofile_backend_id: str
) -> None:
    """A backend naming an absent Snakemake profile fails the run up front."""
    ensure_workflow(api, project)
    run = submit_run(api, project, slurm_noprofile_backend_id, "config/config.yaml")
    status = poll_run(api, run["id"], until=TERMINAL, timeout=120.0)
    assert status == "FAILED", status

    body = api.get(f"/api/v1/runs/{run['id']}").json()
    reason = body["status_reason"] or ""
    assert reason.startswith("Snakemake profile 'missing' not found"), body


def test_cancel_proposes_the_partial_outputs(
    api: httpx.Client, project: dict[str, Any], slurm_backend_id: str
) -> None:
    """Cancelling mid-sleep still proposes what finished, and a later run stays clean.

    `config/slow.yaml` selects `slow_step`, which sleeps 600s once
    `results/output.txt` is already built, alongside the workflow's other
    default targets (samples, shared). Cancelling once `write_output` has
    completed remotely, then finding `results/output.txt` in the run's snapshot
    afterwards, proves the cluster's proposal still runs after a cancellation.
    A fresh run on the same project afterwards proves the slurm-ssh backend tore
    down its controller and Slurm jobs: a surviving controller would trip
    create's live-sibling 409 and that run would fail instead of completing.
    """
    ensure_workflow(api, project)
    run = submit_run(api, project, slurm_backend_id, "config/slow.yaml")

    last = ["<no write_output job>"]

    def write_output_done() -> bool | None:
        jobs = api.get(f"/api/v1/runs/{run['id']}/jobs")
        assert jobs.status_code == 200, jobs.text
        write_output_jobs = [
            j for j in jobs.json()["jobs"] if j["rule"] == "write_output"
        ]
        if write_output_jobs:
            last[0] = write_output_jobs[0]["status"]
        if write_output_jobs and write_output_jobs[0]["status"] == "COMPLETED":
            return True

        # `slow_step`'s 600s sleep guarantees a healthy run is never terminal
        # this early, so a terminal status here means the run itself died
        # (a broken pixi env, a materialise failure, sbatch refusing the job)
        # before write_output finished. Failing fast on that surfaces the real
        # cause instead of burning the whole RUN_TIMEOUT to report "<never fetched>".
        current = api.get(f"/api/v1/runs/{run['id']}")
        assert current.status_code == 200, current.text
        current_body = current.json()
        if current_body["status"] in TERMINAL:
            pytest.fail(f"run {run['id']} went terminal early: {current_body}")
        return None

    wait_for(
        write_output_done,
        timeout=RUN_TIMEOUT,
        interval=POLL_INTERVAL,
        message=lambda: (
            f"run {run['id']}'s write_output job never completed in "
            f"{RUN_TIMEOUT}s, last status {last[0]!r}"
        ),
    )

    cancelled = api.post(f"/api/v1/runs/{run['id']}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    status = poll_run(api, run["id"], until=TERMINAL, timeout=120.0)
    assert status == "CANCELLED", status

    # The proposal runs as part of finalize, which the cancel only requests, so
    # the run's snapshot may land a moment after the terminal status.
    snapshot = _wait_snapshot_of_run(api, project, run["id"])
    paths = {f["path"] for f in snapshot["files"]}
    assert "results/output.txt" in paths, sorted(paths)[:50]
    assert "results/slow.txt" not in paths, sorted(paths)[:50]

    third_run = submit_run(api, project, slurm_backend_id, "config/config.yaml")
    third_status = poll_run(api, third_run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert third_status == "COMPLETED", third_status


def test_a_chat_dispatched_run_naming_slurm_completes_on_it(
    api: httpx.Client, project: dict[str, Any], slurm_backend_id: str
) -> None:
    """The assistant's `run_config` names the backend, the app resolves it."""
    ensure_workflow(api, project)
    session = create_session(api, project["id"])

    turn = run_turn(
        api, session["id"], "!run config/config.yaml slurm", timeout=TOOL_TIMEOUT
    )
    assert turn.status == "complete", turn
    assert [c["name"] for c in turn.tool_calls] == ["run_config"], turn.tool_calls
    result = tool_result(turn)
    assert "run_id" in result, result

    status = poll_run(api, result["run_id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert status == "COMPLETED", status
    run = api.get(f"/api/v1/runs/{result['run_id']}")
    assert run.status_code == 200, run.text
    assert run.json()["backend"]["id"] == slurm_backend_id, run.json()


def test_a_second_project_hits_the_shared_step_in_the_cluster_tier(
    api: httpx.Client, project: dict[str, Any], slurm_backend_id: str
) -> None:
    """The cached rules store and hit through the storage plugin on the cluster.

    The slurm-ssh twin of the local backend's cache-hit test. The first
    project's run stores or hits, the second's always hits. Either way each
    project's mirror holds its cached outputs as links to blobs under
    `<remote_root>/.cache/objects` with pointers in `index/`, no
    `output-cache/` entry is written, and the hub reads them back as files.
    """
    ensure_workflow(api, project)
    first = submit_run(api, project, slurm_backend_id, "config/config.yaml")
    assert poll_run(api, first["id"], until=TERMINAL, timeout=RUN_TIMEOUT) == (
        "COMPLETED"
    )
    first_jobs = run_jobs(api, first["id"])
    first_outcome = cache_outcome(first_jobs, "build_shared")
    assert first_outcome in {"STORED", "HIT"}, first_jobs
    assert rule_cached_count(first_jobs, "build_shared") == (
        1 if first_outcome == "HIT" else 0
    ), first_jobs

    created = api.post("/api/v1/projects/", json={"name": f"{project['name']}-second"})
    assert created.status_code == 201, created.text
    second_project = created.json()
    try:
        ensure_workflow(api, second_project)
        second = submit_run(api, second_project, slurm_backend_id, "config/config.yaml")
        status = poll_run(api, second["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
        assert status == "COMPLETED", status
        second_jobs = run_jobs(api, second["id"])
        for rule in ("build_shared", "build_shared_run"):
            assert cache_outcome(second_jobs, rule) == "HIT", second_jobs
        assert rule_cached_count(second_jobs, "build_shared") == 1, second_jobs
        for job in second_jobs["jobs"]:
            assert job["reason"], job
            if job["rule"] == "per_sample":
                assert job["cache"] is None, job

        assert_stored_in_tier(
            "slurm",
            _TIER_ROOT,
            [
                f"{_mirror(p)}/{output}"
                for p in (project, second_project)
                for output in _CACHED_OUTPUTS
            ],
            [f"{_TIER_ROOT}/output-cache"],
        )

        # The mirror's links into the tier arrive on the hub as readable files.
        for output, text in zip(
            _CACHED_OUTPUTS,
            ["fixture workflow: shared step", "fixture workflow: shared run step"],
            strict=True,
        ):
            content = api.get(
                f"/api/v1/projects/{second_project['id']}/workdir/{output}",
                params={"format": "text"},
            )
            assert content.status_code == 200, content.text
            assert text in content.text, content.text
    finally:
        api.delete(f"/api/v1/projects/{second_project['id']}")
