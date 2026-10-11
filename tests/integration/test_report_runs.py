"""Report cell runs, driven black-box over the compose stack.

One `{python}` cell that plots a figure, run end to end through the real
executor (a local subprocess under `unsafe-process`, a microVM under KVM) and
polled until it renders a PNG. No `sandboxed_stack` fixture: this is the one
report-run test that must pass on both CI shapes, so it carries no sandbox
assertion of its own.
"""

import time
from typing import Any
from uuid import uuid4

import httpx
import pytest

from tests.integration.conftest import POLL_INTERVAL

# The KVM shape boots a fresh microVM and imports matplotlib cold before the
# cell even starts, on top of the run itself.
REPORT_RUN_TIMEOUT = 180.0

PLOT_CELL_MARKDOWN = (
    "```{python}\nimport matplotlib.pyplot as plt\nplt.plot([1, 2])\n```"
)


def test_report_run_renders_a_png_for_a_plotting_cell(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    created = api.post(
        "/api/v1/reports/",
        json={
            "name": f"it-report-{uuid4().hex[:8]}",
            "project_id": project["id"],
            "markdown": PLOT_CELL_MARKDOWN,
        },
    )
    assert created.status_code == 201, created.text
    report = created.json()

    start = api.post(f"/api/v1/reports/{report['id']}/run", json={})
    assert start.status_code == 202, start.text

    deadline = time.monotonic() + REPORT_RUN_TIMEOUT
    outputs: dict[str, Any] | None = None
    state = "<never fetched>"
    while time.monotonic() < deadline:
        response = api.get(f"/api/v1/reports/{report['id']}/outputs")
        if response.status_code != 200:
            pytest.fail(
                f"GET /api/v1/reports/{report['id']}/outputs answered "
                f"{response.status_code}: {response.text[:500]}"
            )
        body = response.json()
        run = body.get("run")
        if run is not None and run["state"] != "running":
            outputs = body
            state = run["state"]
            break
        time.sleep(POLL_INTERVAL)
    if outputs is None:
        pytest.fail(
            f"report {report['id']} run was still {state!r} after {REPORT_RUN_TIMEOUT}s"
        )

    assert state == "done", outputs

    cells = outputs["cells"]
    assert cells, outputs
    cell_outputs = cells[0]["outputs"]
    display_data = [o for o in cell_outputs if o.get("output_type") == "display_data"]
    assert display_data, cell_outputs
    assert display_data[0]["data"].get("image/png"), display_data[0]


def _poll_outputs(
    api: httpx.Client, report_id: str, *, until: Any, what: str
) -> dict[str, Any]:
    deadline = time.monotonic() + REPORT_RUN_TIMEOUT
    body: dict[str, Any] = {}
    while time.monotonic() < deadline:
        response = api.get(f"/api/v1/reports/{report_id}/outputs")
        assert response.status_code == 200, response.text
        body = response.json()
        if until(body.get("run")):
            return body
        time.sleep(POLL_INTERVAL)
    pytest.fail(f"report {report_id} never reached {what}, last seen {body}")


def test_a_stopped_run_frees_the_agent_for_a_fresh_run(
    api: httpx.Client, project: dict[str, Any]
) -> None:
    """The agent's pushes cross containers: a cell sleeping on the agent reports
    `started` to the api, a stop made on the api reaches the agent through its
    next push ack, and a fresh run on the same report then completes."""
    created = api.post(
        "/api/v1/reports/",
        json={
            "name": f"it-report-{uuid4().hex[:8]}",
            "project_id": project["id"],
            "markdown": "```{python}\nimport time\ntime.sleep(30)\n```",
        },
    )
    assert created.status_code == 201, created.text
    report = created.json()

    start = api.post(f"/api/v1/reports/{report['id']}/run", json={})
    assert start.status_code == 202, start.text
    _poll_outputs(
        api,
        report["id"],
        until=lambda run: run is not None and run.get("current") == 0,
        what="the running cell",
    )

    stop = api.post(f"/api/v1/reports/{report['id']}/run/stop")
    assert stop.status_code == 200, stop.text
    stopped = _poll_outputs(
        api,
        report["id"],
        until=lambda run: run is not None and run["state"] == "stopped",
        what="stopped",
    )
    assert stopped["run"]["state"] == "stopped"

    saved = api.put(
        f"/api/v1/reports/{report['id']}",
        json={
            "updated_at": report["updated_at"],
            "markdown": "```{python}\n1 + 1\n```",
        },
    )
    assert saved.status_code == 200, saved.text
    fresh = api.post(f"/api/v1/reports/{report['id']}/run", json={})
    assert fresh.status_code == 202, fresh.text
    done = _poll_outputs(
        api,
        report["id"],
        until=lambda run: run is not None and run["state"] != "running",
        what="a terminal state",
    )
    assert done["run"]["state"] == "done", done
