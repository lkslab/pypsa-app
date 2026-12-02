"""Project snapshots end to end: publish, rebuild a wiped workdir, bucket outage."""

import time
from typing import Any

import httpx
import pytest

from tests.integration.helpers import (
    RUN_TIMEOUT,
    TERMINAL,
    compose_start,
    compose_stop,
    ensure_workflow,
    poll_run,
    service_shell,
    submit_run,
)
from tests.support.waiting import wait_for

PUBLISH_TIMEOUT = 300.0
WARM_RUN_TIMEOUT = 60.0
_PROJECTS_ROOT = "/data/projects"


def _run(api: httpx.Client, run_id: str) -> dict[str, Any]:
    response = api.get(f"/api/v1/runs/{run_id}")
    assert response.status_code == 200, response.text
    return dict(response.json())


def _wait_published(api: httpx.Client, run_id: str) -> dict[str, Any]:
    def published() -> dict[str, Any] | None:
        run = _run(api, run_id)
        return run if run["published"] is True else None

    return wait_for(
        published,
        timeout=PUBLISH_TIMEOUT,
        interval=2.0,
        message=lambda: f"run {run_id} never became published",
    )


def _complete(
    api: httpx.Client, project: dict[str, Any], backend_id: str, timeout: float
) -> dict[str, Any]:
    run = submit_run(api, project, backend_id, "config/config.yaml")
    assert poll_run(api, run["id"], until=TERMINAL, timeout=timeout) == "COMPLETED"
    return _run(api, run["id"])


def test_wiped_workdir_is_rebuilt_from_the_snapshot(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    """After the workdir is deleted, a re-run restores it and has nothing to compute."""
    ensure_workflow(api, project)
    first = _complete(api, project, local_backend_id, RUN_TIMEOUT)
    assert first["work"]["jobs_computed"] >= 1, first
    _wait_published(api, first["id"])

    workdir = f"{_PROJECTS_ROOT}/{project['id']}"
    service_shell("worker", 'rm -rf "$1"', workdir)
    assert service_shell("worker", 'ls "$1" 2>/dev/null || true', workdir) == ""

    second = _complete(api, project, local_backend_id, RUN_TIMEOUT)

    assert second["work"]["up_to_date"] is True, second
    assert second["work"]["jobs_computed"] == 0, second
    listing = api.get(
        f"/api/v1/projects/{project['id']}/workdir", params={"path": "results"}
    )
    assert listing.status_code == 200, listing.text
    assert listing.json(), "the restored workdir has no results"


def test_noop_run_on_a_warm_hub_is_quick_and_up_to_date(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    ensure_workflow(api, project)
    first = _complete(api, project, local_backend_id, RUN_TIMEOUT)
    _wait_published(api, first["id"])

    started = time.monotonic()
    second = _complete(api, project, local_backend_id, WARM_RUN_TIMEOUT)

    assert time.monotonic() - started < WARM_RUN_TIMEOUT
    assert second["work"]["up_to_date"] is True, second


# Stops the bucket, so it is safe only because make test-integration runs serially.
@pytest.mark.xdist_group("bucket-outage")
def test_bucket_outage_leaves_the_run_unpublished_and_blocks_new_runs(
    api: httpx.Client, project: dict[str, Any], local_backend_id: str
) -> None:
    ensure_workflow(api, project)

    compose_stop("garage")
    try:
        # The first run of a fresh workdir writes its outputs, a change to publish.
        run = _complete(api, project, local_backend_id, RUN_TIMEOUT)
        assert run["published"] is False, run

        blocked = api.post(
            "/api/v1/runs/",
            json={
                "project_id": project["id"],
                "configfile": "config/config.yaml",
                "backend_id": local_backend_id,
            },
        )
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["code"] == "publish_pending", blocked.text
    finally:
        compose_start("garage")

    assert _wait_published(api, run["id"])["published"] is True
