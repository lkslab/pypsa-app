"""Launcher container restart, driven by `docker` directly against the stack.

This module is the one sanctioned exception to the integration suite's
no-stack-management rule (see `tests/integration/conftest.py`'s module
docstring). It shells out to `docker restart` on the snakedispatch launcher
container instead of only speaking HTTP to the stack. It stays opt-in and
skips everywhere the target container is not known, unset
`PYPSA_APP_TEST_LAUNCHER_CONTAINER` skips locally and on any stack shape that
was not set up for this test. The `Integration (KVM)` CI job sets it to
`pypsa-app-snakedispatch`.
"""

import os
import time
from typing import Any

import httpx
import pytest

from tests.helpers.docker import docker
from tests.integration.conftest import (
    POLL_INTERVAL,
    RUN_TIMEOUT,
    TERMINAL,
    ensure_workspace,
    poll_run,
    stack_health,
    submit_run,
)

# `local_backend_id` and `sandboxed_stack` are conftest fixtures, resolved by
# pytest through their parameter name alone.


@pytest.fixture(scope="session")
def launcher_container() -> str:
    """The launcher container's name, gating this whole module on opt-in.

    Session-scoped and listed first in the test's parameters so pytest sets
    it up before the also-session-scoped `api` fixture (and anything that
    depends on it, like `sandboxed_stack`) regardless of declaration order
    elsewhere. Fixture setup order is scope-first, declaration-order-second
    within a scope, so a session-scoped fixture requested anywhere in the
    test would otherwise run before a merely module- or function-scoped one
    listed first. An unset env var must skip before any HTTP call, since the
    stack is not even running in most environments this collects in.
    """
    name = os.environ.get("PYPSA_APP_TEST_LAUNCHER_CONTAINER")
    if not name:
        pytest.skip("set PYPSA_APP_TEST_LAUNCHER_CONTAINER to run the restart tests")
    return name


def _wait_for_snakedispatch_recovery(api: httpx.Client, timeout: float) -> None:
    """Poll `/health` until the snakedispatch check leaves `unhealthy`.

    The launcher's own image load and boot probe run in its container's
    lifespan, so the restart's `docker restart` returning is not itself proof
    the launcher can serve requests again.
    """
    deadline = time.monotonic() + timeout
    status = "<never fetched>"
    while time.monotonic() < deadline:
        health = stack_health(api)
        status = health["checks"]["snakedispatch"]["status"]
        if status != "unhealthy":
            return
        time.sleep(POLL_INTERVAL)
    pytest.fail(
        f"snakedispatch health was still {status!r} after {timeout}s post-restart"
    )


def test_launcher_restart_reconciles_the_run_and_recovers(
    launcher_container: str,
    api: httpx.Client,
    project: dict[str, Any],
    local_backend_id: str,
    sandboxed_stack: None,
) -> None:
    """A launcher restart mid-run lands the run on a terminal failure, not a hang.

    Only the snakedispatch launcher container goes down here, not the flow's
    own worker process, so its `monitor` task in `run_flow.py` stays alive
    and keeps bumping the run's heartbeat, so the reconcile poller's stale-
    heartbeat rule never fires. It is `monitor` itself that settles the run,
    and which terminal failure it lands on depends on how the restart races
    its poll loop:

    - The launcher usually recovers within seconds, well inside the ~4-minute
      transient-error retry budget. Its run VM died with the container but the
      control directory is a host-side bind mount that survives, so `status`
      finds the job (no 404) and reports it `exited` with no exit code, since
      the wrapper never wrote one. That maps to FAILED, `REASON_PROCESS_DIED`.
    - Only if the launcher stays unreachable past that retry budget does
      `monitor` give up and land the run on CRASHED, `REASON_BACKEND_UNREACHABLE`.

    Either way this test must see a terminal status with a reason, the stack
    coming back healthy, and a follow-up run in the same project completing
    cleanly, proving the restart neither wedges the launcher nor leaves
    stale state blocking new work.
    """
    ensure_workspace(api, project)
    run = submit_run(api, project, local_backend_id, "config/config.yaml")

    status = poll_run(api, run["id"], until={"RUNNING", *TERMINAL}, timeout=RUN_TIMEOUT)
    assert status == "RUNNING", (
        f"run {run['id']} reached {status} before the launcher restart could land"
    )

    docker("restart", launcher_container)

    _wait_for_snakedispatch_recovery(api, timeout=240.0)

    final_status = poll_run(api, run["id"], until=TERMINAL, timeout=300.0)
    assert final_status in {"FAILED", "CRASHED"}, final_status

    finished = api.get(f"/api/v1/runs/{run['id']}")
    assert finished.status_code == 200, finished.text
    assert finished.json()["status_reason"], finished.json()

    health = stack_health(api)
    assert health["status"] == "healthy", health

    second_run = submit_run(api, project, local_backend_id, "config/config.yaml")
    second_status = poll_run(api, second_run["id"], until=TERMINAL, timeout=RUN_TIMEOUT)
    assert second_status == "COMPLETED", second_status
