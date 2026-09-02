"""The run lifecycle end to end: submit, poll to terminal, read logs and outputs.

These drive the real snakedispatch backend against the fixture workflow the
compose test overlay serves, so a green run here means the whole chain (API,
the Prefect worker executing the run flow, backend registry, snakedispatch,
pixi, snakemake, the shared project tree) actually works together.
"""

from typing import Any

import httpx
import pytest

# Sibling module, not a package import. pytest puts this directory on
# sys.path, which is how a test reaches the shared helpers in conftest.
from conftest import FIXTURE_WORKFLOW_URL, poll_run

# Mirrors `TERMINAL_STATUSES` in the backend. Spelled out rather than imported,
# because the suite is black-box and only knows the public status strings.
TERMINAL = {"COMPLETED", "FAILED", "CANCELLED", "CRASHED"}

# The fixture workflow ships no pixi.lock on purpose, so the first run on a cold
# stack pays a full conda solve and download before snakemake even starts. That
# is minutes, not seconds. The workflow itself finishes instantly afterwards.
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


def test_successful_run_produces_logs_and_outputs(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    """The happy path: the fixture workflow completes and leaves its output behind."""
    run = submit_run(api, project, local_backend_id, "config/config.yaml")
    # Creation returns as soon as the run flow is submitted and its row
    # inserted, before the worker has picked it up: always QUEUED, never a
    # later status racing in.
    assert run["status"] == "QUEUED"
    assert run["workflow"] == FIXTURE_WORKFLOW_URL
    assert run["project_id"] == project["id"]

    status = poll_run(api, run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert status == "COMPLETED"

    # Plain text, because the default response is an SSE stream that a blocking
    # GET would sit on.
    logs = api.get(f"/api/v1/runs/{run['id']}/logs", params={"format": "text"})
    assert logs.status_code == 200, logs.text
    # Not merely non-empty, because snakedispatch ends every finished job's stream
    # with its status, so a body always arrives. The rule's output path is
    # snakemake itself talking, and it is printed by every version.
    assert "output.txt" in logs.text, logs.text[-2000:]

    # `list_workdir` rglobs and stats the whole project tree, which by now holds
    # the workflow's `.pixi` env: tens of thousands of files, walked and then
    # filtered back out. That can outlast the client's default timeout on a
    # bind-mounted volume.
    outputs = api.get(f"/api/v1/runs/{run['id']}/outputs", timeout=180.0)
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

    Not CRASHED, because Snakedispatch's raw ``ERROR`` status (which maps to
    CRASHED) is reserved for a job it could not run at all; any non-zero exit
    code maps to FAILED instead.
    """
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


def test_second_run_with_a_different_workflow_is_a_pin_conflict(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    """A project is pinned to one workflow by its first accepted run.

    The pin is written by that first `POST /runs/`, so it has to be submitted
    here rather than assumed. The run's outcome is irrelevant. The project
    teardown asks snakedispatch to delete it, but that kill is spawned as a
    background task and the workdir is removed without waiting for it, so an
    abandoned run can leave a partial `data/projects/<uuid>/` on the host.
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
