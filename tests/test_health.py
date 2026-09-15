"""The deep health endpoint, one check per dependency rather than one blob.

HTTP seam over the app builders, since what matters is what a caller
actually receives, the JSON shape and the status code, not the internal
report type. Prefect is never live, the worker check gets a fake
`get_client`, the prefect check gets `respx`.
"""

import asyncio
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.observability import health as health_module
from pypsa_app.backend.services.backend_registry import BackendRegistry
from snakedispatch.models import HealthResponse
from tests.test_app_wiring import build, build_authenticated

PREFECT_URL = "http://prefect:4200/api"
AGENT_URL = "http://agent:9000"


@pytest.fixture(autouse=True)
def _isolated_database(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The database check reads the process-global settings, same as the rest
    of the app. Point it at a private sqlite file so the test doesn't depend
    on whatever the real data directory holds."""
    monkeypatch.setattr(
        settings_module.settings, "database_url", f"sqlite:///{tmp_path}/health.db"
    )


def _with_backend(**overrides: object) -> Any:
    return build_authenticated(
        snakedispatch_backends="cluster=http://sd:8000",
        prefect_api_url=PREFECT_URL,
        **overrides,
    )


def _fake_get_client(deployments: list[object]) -> Any:
    @asynccontextmanager
    async def get_client() -> AsyncIterator[Any]:
        async def read_deployments(**_kwargs: object) -> list[object]:
            return deployments

        yield SimpleNamespace(read_deployments=read_deployments)

    return get_client


def _deployment(last_polled: datetime | None) -> SimpleNamespace:
    return SimpleNamespace(last_polled=last_polled)


def _hanging_get_client() -> Any:
    @asynccontextmanager
    async def get_client() -> AsyncIterator[Any]:
        async def read_deployments(**_kwargs: object) -> list[object]:
            await asyncio.sleep(10)
            return []

        yield SimpleNamespace(read_deployments=read_deployments)

    return get_client


def test_local_health_checks() -> None:
    app = build()
    app.state.local_prefect = SimpleNamespace(is_serving=False)
    response = TestClient(app).get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "local"
    checks = body["checks"]
    assert checks["database"] == {"status": "healthy", "detail": ""}
    assert checks["cache"] == {"status": "healthy", "detail": "memory"}
    assert checks["prefect"] == {"status": "skipped", "detail": ""}
    assert checks["worker"]["status"] == "unhealthy"
    assert body["status"] == "degraded"

    app.state.local_prefect = SimpleNamespace(is_serving=True)
    body = TestClient(app).get("/health").json()
    assert body["checks"]["worker"] == {"status": "healthy", "detail": ""}
    assert body["status"] == "healthy"


def test_server_health_fresh_worker_is_healthy(monkeypatch: pytest.MonkeyPatch) -> None:
    fresh = datetime.now(UTC) - timedelta(seconds=5)
    monkeypatch.setattr(
        health_module, "get_client", _fake_get_client([_deployment(fresh)])
    )
    monkeypatch.setattr(
        health_module, "get_cache_service", lambda: SimpleNamespace(ping=lambda: True)
    )

    with respx.mock:
        respx.get(f"{PREFECT_URL}/health").mock(return_value=httpx.Response(200))
        response = TestClient(_with_backend()).get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "server"
    assert body["status"] == "healthy"
    assert body["checks"]["prefect"] == {"status": "healthy", "detail": ""}
    assert body["checks"]["worker"]["status"] == "healthy"
    # The detail reports how long ago the worker last polled; the deployment was
    # marked 5s stale, so the age is at least 5s (a hair more on a slow runner).
    detail = body["checks"]["worker"]["detail"]
    match = re.fullmatch(r"last polled (\d+)s ago", detail)
    assert match is not None, detail
    assert int(match.group(1)) >= 5


def test_server_health_prefect_unreachable_is_degraded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(health_module, "get_client", _fake_get_client([]))

    with respx.mock:
        respx.get(f"{PREFECT_URL}/health").mock(
            side_effect=httpx.ConnectError("refused")
        )
        response = TestClient(_with_backend()).get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["checks"]["prefect"]["status"] == "unhealthy"


def test_server_health_stale_worker_is_degraded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stale = datetime.now(UTC) - timedelta(seconds=600)
    monkeypatch.setattr(
        health_module, "get_client", _fake_get_client([_deployment(stale)])
    )

    with respx.mock:
        respx.get(f"{PREFECT_URL}/health").mock(return_value=httpx.Response(200))
        response = TestClient(_with_backend()).get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    worker = body["checks"]["worker"]
    assert worker["status"] == "unhealthy"
    # The deployment was marked 600s stale; the reported age is at least that
    # (a hair more on a slow runner, so match the number rather than substring).
    match = re.fullmatch(r"last polled (\d+)s ago", worker["detail"])
    assert match is not None, worker["detail"]
    assert int(match.group(1)) >= 600


def test_server_health_worker_probe_times_out_quickly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hung Prefect call must not stall /health past the compose healthcheck's
    5s timeout. The probe gives up at 3s."""
    monkeypatch.setattr(health_module, "get_client", _hanging_get_client())

    with respx.mock:
        respx.get(f"{PREFECT_URL}/health").mock(return_value=httpx.Response(200))
        started = time.monotonic()
        response = TestClient(_with_backend()).get("/health")
        elapsed = time.monotonic() - started

    assert elapsed < 5
    assert response.status_code == 200
    assert response.json()["checks"]["worker"]["status"] == "unhealthy"


def test_database_failure_is_unhealthy_with_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _raise_new_session() -> Any:
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(health_module, "new_session", _raise_new_session)

    response = TestClient(build()).get("/health")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unhealthy"
    assert body["checks"]["database"]["status"] == "unhealthy"


def test_server_health_no_backends_skips_prefect_and_worker() -> None:
    response = TestClient(build_authenticated()).get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["checks"]["prefect"] == {"status": "skipped", "detail": ""}
    assert body["checks"]["worker"] == {"status": "skipped", "detail": ""}


# --- agent / snakedispatch -----------------------------------------------------


def test_local_health_skips_agent_and_snakedispatch() -> None:
    body = TestClient(build()).get("/health").json()

    assert body["checks"]["agent"] == {"status": "skipped", "detail": ""}
    assert body["checks"]["snakedispatch"] == {"status": "skipped", "detail": ""}


def _with_agent(**overrides: object) -> Any:
    # No snakedispatch_backends/prefect_api_url: runs stay disabled, so the
    # prefect/worker checks are skipped and this test only has the agent
    # probe to mock.
    return build_authenticated(
        agent_service_url=AGENT_URL, agent_service_secret="s", **overrides
    )


def test_agent_unsafe_process_is_unsandboxed_but_overall_healthy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        health_module, "get_cache_service", lambda: SimpleNamespace(ping=lambda: True)
    )
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(
            return_value=httpx.Response(
                200, json={"status": "ok", "runtime": "unsafe-process"}
            )
        )
        response = TestClient(_with_agent()).get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["checks"]["agent"] == {
        "status": "unsandboxed",
        "detail": "unsafe-process",
    }
    assert body["status"] == "healthy"


def test_agent_microvm_with_digest_is_healthy() -> None:
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(
            return_value=httpx.Response(
                200,
                json={
                    "status": "ok",
                    "runtime": "microvm",
                    "image_digest": "sha256:abc",
                },
            )
        )
        response = TestClient(_with_agent()).get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["checks"]["agent"]["status"] == "healthy"
    assert "sha256:abc" in body["checks"]["agent"]["detail"]


def test_agent_unreachable_is_unhealthy_and_degrades_overall() -> None:
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(side_effect=httpx.ConnectError("refused"))
        response = TestClient(_with_agent()).get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["checks"]["agent"]["status"] == "unhealthy"
    assert body["status"] == "degraded"


def _registry_with_backends(
    monkeypatch: pytest.MonkeyPatch, healths: dict[str, HealthResponse | None]
) -> BackendRegistry:
    import uuid

    from pypsa_app.backend.services import backend_registry as backend_registry_module

    monkeypatch.setattr(
        backend_registry_module,
        "compute_backend_for",
        lambda row: _StubBackend(healths[row.name]),
    )
    registry = BackendRegistry()
    for name in healths:
        registry.register(uuid.uuid4(), name, f"http://{name}.invalid")
    return registry


class _StubBackend:
    def __init__(self, health: HealthResponse | None) -> None:
        self._health = health

    def health(self) -> HealthResponse | None:
        return self._health


def test_snakedispatch_one_backend_unreachable_is_unhealthy_naming_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = _registry_with_backends(monkeypatch, {"cluster": None})
    app = build_authenticated()
    app.state.backend_registry = registry

    body = TestClient(app).get("/health").json()

    assert body["checks"]["snakedispatch"]["status"] == "unhealthy"
    assert "cluster" in body["checks"]["snakedispatch"]["detail"]


def test_snakedispatch_one_unsafe_process_backend_is_unsandboxed_naming_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        health_module, "get_cache_service", lambda: SimpleNamespace(ping=lambda: True)
    )
    registry = _registry_with_backends(
        monkeypatch,
        {
            "cluster": HealthResponse(
                status="ok", transport=True, runtime="unsafe-process"
            ),
            "hpc": HealthResponse(status="ok", transport=True, runtime="disabled"),
        },
    )
    app = build_authenticated()
    app.state.backend_registry = registry

    body = TestClient(app).get("/health").json()

    assert body["checks"]["snakedispatch"]["status"] == "unsandboxed"
    assert "cluster" in body["checks"]["snakedispatch"]["detail"]
    assert body["status"] == "healthy"
