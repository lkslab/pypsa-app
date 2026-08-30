"""The run lifecycle end to end: submit, poll to terminal, read logs and outputs.

These drive the real snakedispatch backend against the fixture workflow the
compose test overlay serves, so a green run here means the whole chain — API,
backend registry, snakedispatch, pixi, snakemake, the shared project tree —
actually works together.
"""

from typing import Any

import httpx
import pytest

# Sibling module, not a package import: pytest puts this directory on
# sys.path, which is how a test reaches the shared helpers in conftest.
from conftest import FIXTURE_WORKFLOW_URL, poll_run

# Mirrors `TERMINAL_STATUSES` in the backend. Spelled out rather than imported,
# because the suite is black-box: it only knows the public status strings.
TERMINAL = {"COMPLETED", "FAILED", "ERROR", "CANCELLED"}

# The fixture workflow ships no pixi.lock on purpose, so the first run on a cold
# stack pays a full conda solve and download before snakemake even starts. That
# is minutes, not seconds; the workflow itself finishes instantly afterwards.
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
        "check SNAKEDISPATCH_BACKENDS in compose/.env.local"
    )
    assert local["is_active"] is True
    return str(local["id"])


def submit_run(
    api: httpx.Client,
    project: dict[str, Any],
    backend_id: str,
    configfile: str,
) -> dict[str, Any]:
    """Submit a run of the fixture workflow and return the created run.

    No `git_ref`: per-run ref switching is gone, and passing one to a project
    with nothing pinned yet is a 409. The clone resolves the repo's own default
    branch instead.
    """
    response = api.post(
        "/api/v1/runs/",
        json={
            "project_id": project["id"],
            "workflow": FIXTURE_WORKFLOW_URL,
            "configfile": configfile,
            "backend_id": backend_id,
        },
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


def test_backends_lists_the_local_backend(
    api: httpx.Client, local_backend_id: str
) -> None:
    """`GET /runs/backends` advertises the backend the rest of this file submits to."""
    response = api.get("/api/v1/runs/backends")
    assert response.status_code == 200, response.text
    entry = next(b for b in response.json() if b["id"] == local_backend_id)
    assert entry["name"] == "local"
    assert entry["is_active"] is True


def test_successful_run_produces_logs_and_outputs(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    """The happy path: the fixture workflow completes and leaves its output behind."""
    run = submit_run(api, project, local_backend_id, "config/config.yaml")
    assert run["status"] not in TERMINAL
    assert run["workflow"] == FIXTURE_WORKFLOW_URL
    assert run["project_id"] == project["id"]

    status = poll_run(api, run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert status == "COMPLETED"

    # Plain text, because the default response is an SSE stream that a blocking
    # GET would sit on.
    logs = api.get(f"/api/v1/runs/{run['id']}/logs", params={"format": "text"})
    assert logs.status_code == 200, logs.text
    assert logs.text.strip()

    outputs = api.get(f"/api/v1/runs/{run['id']}/outputs")
    assert outputs.status_code == 200, outputs.text
    # Paths are relative to the project workdir, and the workflow is cloned into
    # `workflow/` inside it, so the rule's `results/output.txt` is listed under
    # that prefix.
    paths = [entry["path"] for entry in outputs.json()]
    assert any(path.endswith("results/output.txt") for path in paths), paths


def test_failing_run_reaches_a_failed_status(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    """`config/fail.yaml` makes the single rule exit 1, which surfaces as FAILED.

    Not ERROR: snakedispatch reserves that for a job it could not run at all and
    maps any non-zero exit code to FAILED.
    """
    run = submit_run(api, project, local_backend_id, "config/fail.yaml")

    status = poll_run(api, run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert status == "FAILED"


def test_second_run_with_a_different_workflow_is_a_pin_conflict(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    """A project is pinned to one workflow by its first accepted run.

    The pin is written by that first `POST /runs/`, so it has to be submitted
    here rather than assumed; the run's outcome is irrelevant and the project
    teardown cancels it.
    """
    submit_run(api, project, local_backend_id, "config/config.yaml")

    conflicting = api.post(
        "/api/v1/runs/",
        json={
            "project_id": project["id"],
            "workflow": "https://example.invalid/other-workflow.git",
            "configfile": "config/config.yaml",
            "backend_id": local_backend_id,
        },
    )
    assert conflicting.status_code == 409, conflicting.text
    assert conflicting.json()["detail"] == (
        "project is already pinned to a different workflow"
    )
