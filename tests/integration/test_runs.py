"""The run lifecycle end to end: submit, poll to terminal, read logs and outputs.

These drive the real snakedispatch backend against the fixture workflow the
compose test overlay serves, so a green run here means the whole chain (API,
the Prefect worker executing the run flow, backend registry, snakedispatch,
pixi, snakemake, the shared project tree) actually works together.
"""

from typing import Any

import httpx
import pytest

from tests.integration.conftest import FIXTURE_WORKFLOW_URL, ensure_workspace, poll_run

# Mirrors `TERMINAL_STATUSES` in the backend. Spelled out rather than imported,
# because the suite is black-box and only knows the public status strings.
TERMINAL = {"COMPLETED", "FAILED", "CANCELLED", "CRASHED"}

# The fixture workflow does ship a pixi.lock, but the first run on a cold stack
# still pays for installing that env from scratch before snakemake even starts.
# That is minutes, not seconds. The workflow itself finishes instantly afterwards.
RUN_TIMEOUT = 600.0


@pytest.fixture(scope="session")
def local_backend_id(api: httpx.Client) -> str:
    """The id of the `local` snakedispatch backend every run in this file uses."""
    response = api.get("/api/v1/runs/backends")
    assert response.status_code == 200, response.text
    backends = response.json()
    local = next((b for b in backends if b["name"] == "local"), None)
    assert local is not None, (
        f"no backend named 'local' among {[b['name'] for b in backends]}; "
        "check SNAKEDISPATCH_BACKENDS in compose/compose.test.yaml"
    )
    return str(local["id"])


def submit_run(
    api: httpx.Client,
    project: dict[str, Any],
    backend_id: str,
    configfile: str,
) -> dict[str, Any]:
    """Submit a run of the fixture workflow and return the created run.

    No `workflow` here: the project's workspace pins it, so `ensure_workspace`
    must have run first.
    """
    response = api.post(
        "/api/v1/runs/",
        json={
            "project_id": project["id"],
            "configfile": configfile,
            "backend_id": backend_id,
        },
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


def test_successful_run_produces_logs_and_outputs(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    """The happy path: the fixture workflow completes and leaves its output behind."""
    ensure_workspace(api, project)
    run = submit_run(api, project, local_backend_id, "config/config.yaml")
    # Creation returns as soon as the run flow is submitted and its row
    # inserted, before the worker has picked it up: always QUEUED, never a
    # later status racing in.
    assert run["status"] == "QUEUED"
    assert run["workflow"] == FIXTURE_WORKFLOW_URL
    assert run["project_id"] == project["id"]

    status = poll_run(api, run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert status == "COMPLETED"

    # Equal and at least 1 proves the logger plugin was discovered, ran inside
    # the workflow's own pixi env, and its job-finished events reached the row
    # through the flow, rather than the run merely finishing regardless.
    finished = api.get(f"/api/v1/runs/{run['id']}")
    assert finished.status_code == 200, finished.text
    body = finished.json()
    missing = (
        f"missing job counts on a completed run, plugin probe likely degraded: {body}"
    )
    assert body["total_job_count"] is not None, missing
    assert body["jobs_finished"] is not None, missing
    assert body["total_job_count"] == body["jobs_finished"] >= 1, body

    # Plain text, because the default response is an SSE stream that a blocking
    # GET would sit on.
    logs = api.get(f"/api/v1/runs/{run['id']}/logs", params={"format": "text"})
    assert logs.status_code == 200, logs.text
    # Not merely non-empty, because snakedispatch ends every finished job's stream
    # with its status, so a body always arrives. The rule's output path is
    # snakemake itself talking, and it is printed by every version.
    assert "output.txt" in logs.text, logs.text[-2000:]

    listing = api.get(
        f"/api/v1/projects/{project['id']}/workdir", params={"path": "results"}
    )
    assert listing.status_code == 200, listing.text
    # Paths are relative to the project workdir, which is the workflow checkout
    # itself, so the rule's output is listed at `results/output.txt` with no prefix.
    paths = [entry["path"] for entry in listing.json()["entries"]]
    assert "results/output.txt" in paths, paths

    # The jobs endpoint projects one row per Snakemake job: `per_sample` runs
    # twice (wildcards a/b) and `write_output` once, each COMPLETED with its
    # benchmark TSV parsed into `max_rss_mb`, proving the launcher's per-job
    # events (including the logger plugin's own `benchmark` event) reached
    # `run_jobs` through the flow rather than only the run's own terminal status.
    jobs = api.get(f"/api/v1/runs/{run['id']}/jobs")
    assert jobs.status_code == 200, jobs.text
    jobs_body = jobs.json()
    per_sample_jobs = [j for j in jobs_body["jobs"] if j["rule"] == "per_sample"]
    assert len(per_sample_jobs) == 2, jobs_body
    sample_wildcards = {job["wildcards"].get("sample") for job in per_sample_jobs}
    assert sample_wildcards == {"a", "b"}, jobs_body
    for job in per_sample_jobs:
        assert job["status"] == "COMPLETED", job
        assert job["max_rss_mb"] is not None, job

    write_output_jobs = [j for j in jobs_body["jobs"] if j["rule"] == "write_output"]
    assert len(write_output_jobs) == 1, jobs_body
    assert write_output_jobs[0]["status"] == "COMPLETED", write_output_jobs[0]


def test_failing_run_reaches_a_failed_status(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    """`config/fail.yaml` makes the single rule exit 1, which surfaces as FAILED.

    Not CRASHED, because Snakedispatch's raw ``ERROR`` status (which maps to
    CRASHED) is reserved for a job it could not run at all; any non-zero exit
    code maps to FAILED instead.
    """
    ensure_workspace(api, project)
    run = submit_run(api, project, local_backend_id, "config/fail.yaml")

    status = poll_run(api, run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert status == "FAILED"

    # FAILED is also what a failed pixi solve or an offline runner looks like,
    # since the wrapper maps every non-zero exit to it. The rule's own message says
    # snakemake really got that far. Its stderr lands in the log because the
    # wrapper redirects the whole run with `> .stdout.log 2>&1`.
    logs = api.get(f"/api/v1/runs/{run['id']}/logs", params={"format": "text"})
    assert logs.status_code == 200, logs.text
    assert "fixture workflow: failing on purpose" in logs.text, logs.text[-2000:]

    # The run's own `failed_job`/`error` summary and the jobs endpoint agree:
    # `write_output` is the one job that failed, both `per_sample` jobs (which
    # have no dependency on it) still ran to completion.
    finished = api.get(f"/api/v1/runs/{run['id']}")
    assert finished.status_code == 200, finished.text
    body = finished.json()
    assert body["error"], body
    failed_job = body["failed_job"]
    assert failed_job is not None, body
    assert failed_job["rule"] == "write_output", failed_job
    assert failed_job["error_message"], failed_job

    jobs = api.get(f"/api/v1/runs/{run['id']}/jobs")
    assert jobs.status_code == 200, jobs.text
    jobs_body = jobs.json()
    write_output_jobs = [j for j in jobs_body["jobs"] if j["rule"] == "write_output"]
    assert len(write_output_jobs) == 1, jobs_body
    assert write_output_jobs[0]["status"] == "FAILED", write_output_jobs[0]

    per_sample_jobs = [j for j in jobs_body["jobs"] if j["rule"] == "per_sample"]
    assert len(per_sample_jobs) == 2, jobs_body
    for job in per_sample_jobs:
        assert job["status"] == "COMPLETED", job


def test_run_without_a_workspace_is_rejected(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    """A fresh project has no workspace yet, so `POST /runs/` refuses the run."""
    response = api.post(
        "/api/v1/runs/",
        json={
            "project_id": project["id"],
            "configfile": "config/config.yaml",
            "backend_id": local_backend_id,
        },
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == (
        "project has no workflow; create a workspace first"
    )


def test_second_workspace_creation_is_a_conflict(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    """A project's workspace, once created, cannot be replaced by a second POST.

    The endpoint's readiness check fires before it would compare the new
    workflow URL against the pinned one, so even an unrelated workflow gets
    the same "already has a workspace" detail rather than a pin-conflict one.
    """
    ensure_workspace(api, project)

    conflicting = api.post(
        f"/api/v1/projects/{project['id']}/workspace",
        json={"workflow": "https://example.invalid/other-workflow.git"},
    )
    assert conflicting.status_code == 409, conflicting.text
    assert conflicting.json()["detail"] == "project already has a workspace"
