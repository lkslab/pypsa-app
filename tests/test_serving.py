"""What `tasks/serving.py` still does: the ephemeral Prefect environment, the probes.

No flows are served, so the worker probes report healthy and the local wiring
only configures the environment.
"""

import httpx
import pytest
import respx

from pypsa_app.backend.tasks import serving
from tests.helpers.settings import settings_override

# Captured at import time, before the autouse fixture in conftest.py neuters
# LocalPrefect.start for the rest of this suite, so the idempotency test below
# can restore the real implementation for itself.
_REAL_LOCAL_PREFECT_START = serving.LocalPrefect.start

PREFECT_URL = "http://prefect:4200/api"


def test_local_prefect_start_configures_the_environment_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(serving.LocalPrefect, "start", _REAL_LOCAL_PREFECT_START)
    calls: list[None] = []
    monkeypatch.setattr(
        serving, "_configure_ephemeral_prefect", lambda: calls.append(None)
    )

    local_prefect = serving.LocalPrefect()
    local_prefect.start()
    local_prefect.start()

    assert len(calls) == 1


@pytest.mark.parametrize(
    "probe_cls", [serving.LocalWorkerProbe, serving.ServerWorkerProbe]
)
async def test_worker_probes_report_healthy_with_no_served_flows(
    probe_cls: type[serving.LocalWorkerProbe],
) -> None:
    probe = probe_cls()

    assert probe.name == "worker"
    assert await probe.check() == {"status": "healthy", "detail": "no served flows"}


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
