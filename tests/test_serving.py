"""What the serve loop publishes.

The runtime side of serving (the ephemeral API, the daemon thread) is covered
end-to-end elsewhere; what is pinned here is the deployment table itself, since
a flow missing from it is a job that never runs and a name drift is a
`run_deployment` lookup that 404s.
"""

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx

from pypsa_app.backend.tasks import serving
from tests.helpers.settings import settings_override

pytestmark = pytest.mark.prefect

# Captured at import time, before the `prefect`-marker autouse fixture in
# conftest.py neuters LocalPrefect.start for the rest of this suite, so the
# idempotency test below can restore the real implementation for itself.
_REAL_LOCAL_PREFECT_START = serving.LocalPrefect.start

# Prefect derives a deployment's flow name from the function name.
EXPECTED_FLOW_NAMES = {
    "clone-workflow-flow",
    "convert-network-flow",
    "upload-network-flow",
    "upload-network-from-url-flow",
    "regenerate-figure-flow",
}


def test_all_deployments_covers_every_flow() -> None:
    deployments = serving.all_deployments()

    assert len(deployments) == len(EXPECTED_FLOW_NAMES)
    assert {d.flow_name for d in deployments} == EXPECTED_FLOW_NAMES


def test_all_deployments_share_one_deployment_name() -> None:
    assert serving.DEPLOYMENT_NAME == "pypsa-app"
    assert {d.name for d in serving.all_deployments()} == {serving.DEPLOYMENT_NAME}


def test_run_deployments_are_served_under_their_own_name() -> None:
    deployments = serving.run_deployments()

    assert serving.RUN_DEPLOYMENT_NAME == "pypsa-app-runs"
    assert [d.flow_name for d in deployments] == ["run-workflow", "adopt-run"]
    assert {d.name for d in deployments} == {serving.RUN_DEPLOYMENT_NAME}


def test_run_deployments_are_disjoint_from_the_task_deployments() -> None:
    task_flows = {d.flow_name for d in serving.all_deployments()}

    assert not task_flows & {d.flow_name for d in serving.run_deployments()}


async def test_deployments_are_built_even_on_the_event_loop_thread() -> None:
    """`to_deployment` is async-dispatched: in async context it hands back a
    coroutine, and prefect's `serve()` chokes on those. The local lifespan runs
    on the loop thread, so the builders must force the sync path."""
    from prefect.deployments.runner import RunnerDeployment

    built = [*serving.all_deployments(), *serving.run_deployments()]

    assert built
    assert all(isinstance(d, RunnerDeployment) for d in built)


class _StubThread:
    """Stands in for the real daemon thread `_start_serve_thread` hands back."""

    def is_alive(self) -> bool:
        return True


def test_local_prefect_start_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    """A second `start()` while already serving is a no-op: both serve loops
    are started exactly once, and `is_serving` only flips once they are."""
    # The `prefect`-marker autouse fixture neuters LocalPrefect.start for the
    # rest of this suite; restore the real implementation for this test alone.
    monkeypatch.setattr(serving.LocalPrefect, "start", _REAL_LOCAL_PREFECT_START)
    monkeypatch.setattr(serving, "_configure_ephemeral_prefect", lambda: None)

    calls: list[tuple[str, int]] = []

    def fake_start_serve_thread(build, limit, name):
        calls.append((name, limit))
        return _StubThread()

    monkeypatch.setattr(serving, "_start_serve_thread", fake_start_serve_thread)

    local_prefect = serving.LocalPrefect()
    assert local_prefect.is_serving is False

    local_prefect.start()
    local_prefect.start()

    assert calls == [
        ("prefect-serve", serving.settings.worker_concurrency),
        ("prefect-serve-runs", serving.settings.run_concurrency),
    ]
    assert local_prefect.is_serving is True


# --- health probes -----------------------------------------------------------

PREFECT_URL = "http://prefect:4200/api"


def _fake_get_client(deployments: list[object]) -> Any:
    @asynccontextmanager
    async def get_client() -> AsyncIterator[Any]:
        async def read_deployments(**_kwargs: object) -> list[object]:
            return deployments

        yield SimpleNamespace(read_deployments=read_deployments)

    return get_client


def _deployment(last_polled: datetime | None) -> SimpleNamespace:
    return SimpleNamespace(last_polled=last_polled)


async def test_local_worker_probe_follows_the_serve_threads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local_prefect = serving.LocalPrefect()
    probe = serving.LocalWorkerProbe(local_prefect)

    assert probe.name == "worker"
    assert await probe.check() == {
        "status": "unhealthy",
        "detail": "serve threads not running",
    }

    monkeypatch.setattr(
        serving.LocalPrefect, "is_serving", property(lambda _self: True)
    )
    assert await probe.check() == {"status": "healthy", "detail": ""}


@pytest.mark.parametrize(
    ("age", "status"), [(5, "healthy"), (600, "unhealthy")], ids=["fresh", "stale"]
)
async def test_server_worker_probe_ages_the_freshest_poll(
    monkeypatch: pytest.MonkeyPatch, age: int, status: str
) -> None:
    polled = datetime.now(UTC) - timedelta(seconds=age)
    monkeypatch.setattr(serving, "get_client", _fake_get_client([_deployment(polled)]))

    check = await serving.ServerWorkerProbe().check()

    assert serving.ServerWorkerProbe.name == "worker"
    assert check["status"] == status
    match = re.fullmatch(r"last polled (\d+)s ago", check["detail"])
    assert match
    assert int(match.group(1)) >= age


async def test_server_worker_probe_without_a_deployment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(serving, "get_client", _fake_get_client([]))

    assert await serving.ServerWorkerProbe().check() == {
        "status": "unhealthy",
        "detail": "no worker deployment found",
    }


async def test_server_worker_probe_never_polled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(serving, "get_client", _fake_get_client([_deployment(None)]))

    check = await serving.ServerWorkerProbe().check()

    assert check == {"status": "unhealthy", "detail": "no worker deployment found"}


async def test_server_worker_probe_lets_a_client_failure_propagate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    @asynccontextmanager
    async def get_client() -> AsyncIterator[Any]:
        raise RuntimeError("prefect is down")
        yield

    monkeypatch.setattr(serving, "get_client", get_client)

    with pytest.raises(RuntimeError, match="prefect is down"):
        await serving.ServerWorkerProbe().check()


async def test_prefect_probe_reads_the_api_health() -> None:
    settings_override(
        mode="server",
        database_url="postgresql://x/y",
        redis_url="redis://localhost:6379/0",
        prefect_api_url=PREFECT_URL,
    )
    probe = serving.PrefectProbe()

    with respx.mock:
        route = respx.get(f"{PREFECT_URL}/health")
        route.mock(return_value=httpx.Response(200, json=True))
        assert await probe.check() == {"status": "healthy", "detail": ""}

        route.mock(side_effect=httpx.ConnectError("refused"))
        unreachable = await probe.check()

        route.mock(return_value=httpx.Response(500))
        failing = await probe.check()

    assert probe.name == "prefect"
    assert unreachable["status"] == "unhealthy"
    assert failing == {"status": "unhealthy", "detail": "HTTP 500"}
