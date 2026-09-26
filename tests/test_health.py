"""The deep health endpoint, one check per dependency rather than one blob.

HTTP seam over the app builders, since what matters is what a caller
actually receives, the JSON shape and the status code, not the internal
report type. Prefect is never live, the worker check gets a fake
`get_client`, the prefect check gets `respx`.
"""

import asyncio
import re
import threading
import time
import uuid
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
from pypsa_app.backend.models import BackendType, SnakedispatchBackend
from pypsa_app.backend.observability import health as health_module
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from snakedispatch.models import HealthResponse
from tests.helpers.compute import FakeComputeBackend
from tests.test_app_wiring import build, build_authenticated

PREFECT_URL = "http://prefect:4200/api"
AGENT_URL = "http://agent:9000"


def _launcher_row(name: str) -> SnakedispatchBackend:
    return SnakedispatchBackend(
        id=uuid.uuid4(),
        name=name,
        type=BackendType.LAUNCHER,
        url=f"http://{name}.invalid",
    )


@pytest.fixture(autouse=True)
def _isolated_database(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The database check reads the process-global settings, same as the rest
    of the app. Point it at a private sqlite file so the test doesn't depend
    on whatever the real data directory holds."""
    monkeypatch.setattr(
        settings_module.settings, "database_url", f"sqlite:///{tmp_path}/health.db"
    )


def _with_backend(tmp_path: Path, **overrides: object) -> Any:
    backends_path = tmp_path / "backends.yaml"
    backends_path.write_text(
        "backends:\n  - name: cluster\n    type: launcher\n    url: http://sd:8000\n"
    )
    return build_authenticated(
        backends_file=str(backends_path),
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


def test_server_health_fresh_worker_is_healthy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fresh = datetime.now(UTC) - timedelta(seconds=5)
    monkeypatch.setattr(
        health_module, "get_client", _fake_get_client([_deployment(fresh)])
    )
    monkeypatch.setattr(
        health_module, "get_cache_service", lambda: SimpleNamespace(ping=lambda: True)
    )

    with respx.mock:
        respx.get(f"{PREFECT_URL}/health").mock(return_value=httpx.Response(200))
        response = TestClient(_with_backend(tmp_path)).get("/health")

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
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(health_module, "get_client", _fake_get_client([]))

    with respx.mock:
        respx.get(f"{PREFECT_URL}/health").mock(
            side_effect=httpx.ConnectError("refused")
        )
        response = TestClient(_with_backend(tmp_path)).get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["checks"]["prefect"]["status"] == "unhealthy"


def test_server_health_stale_worker_is_degraded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    stale = datetime.now(UTC) - timedelta(seconds=600)
    monkeypatch.setattr(
        health_module, "get_client", _fake_get_client([_deployment(stale)])
    )

    with respx.mock:
        respx.get(f"{PREFECT_URL}/health").mock(return_value=httpx.Response(200))
        response = TestClient(_with_backend(tmp_path)).get("/health")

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
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A hung Prefect call must not stall /health past the compose healthcheck's
    5s timeout. The probe gives up at 3s."""
    monkeypatch.setattr(health_module, "get_client", _hanging_get_client())

    with respx.mock:
        respx.get(f"{PREFECT_URL}/health").mock(return_value=httpx.Response(200))
        started = time.monotonic()
        response = TestClient(_with_backend(tmp_path)).get("/health")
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
    # No backends_file/prefect_api_url, so runs stay disabled, the
    # prefect/worker checks are skipped, and this test only has the agent
    # probe to mock.
    return build_authenticated(
        agent_service_url=AGENT_URL,
        agent_service_secret="s",
        agent_app_url="http://api:8000",
        **overrides,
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
        app = _with_agent(agent_exec_runtime="unsafe-process")
        response = TestClient(app).get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["checks"]["agent"] == {
        "status": "unsandboxed",
        "detail": "unsafe-process",
    }
    assert body["status"] == "healthy"


def test_agent_runtime_mismatch_is_unhealthy_and_degrades_overall() -> None:
    """Boot-time `verify_agent_runtime` only warns when the agent is not up
    yet (the base compose stack does not order api after agent), so the
    ongoing check has to be the place a mismatched pair surfaces."""
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(
            return_value=httpx.Response(
                200, json={"status": "ok", "runtime": "unsafe-process"}
            )
        )
        app = _with_agent(agent_exec_runtime="microvm")
        response = TestClient(app).get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["checks"]["agent"] == {
        "status": "unhealthy",
        "detail": "agent reports runtime unsafe-process, AGENT_EXEC_RUNTIME=microvm",
    }
    assert body["status"] == "degraded"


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
        app = _with_agent(agent_exec_runtime="microvm")
        response = TestClient(app).get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["checks"]["agent"]["status"] == "healthy"
    assert "sha256:abc" in body["checks"]["agent"]["detail"]


def test_agent_microvm_without_digest_is_unhealthy() -> None:
    """`verify_agent_runtime` refuses to boot on this at startup; the ongoing
    `/health` check must not quietly accept it once running."""
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(
            return_value=httpx.Response(
                200,
                json={"status": "ok", "runtime": "microvm", "image_digest": None},
            )
        )
        app = _with_agent(agent_exec_runtime="microvm")
        response = TestClient(app).get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["checks"]["agent"]["status"] == "unhealthy"
    assert "digest" in body["checks"]["agent"]["detail"]
    assert body["status"] == "degraded"


def test_agent_unreachable_is_unhealthy_and_degrades_overall() -> None:
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(side_effect=httpx.ConnectError("refused"))
        response = TestClient(_with_agent()).get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["checks"]["agent"] == {
        "status": "unhealthy",
        "detail": "agent service unreachable",
    }
    assert body["status"] == "degraded"


def test_agent_unparseable_payload_is_unhealthy_with_a_distinct_detail() -> None:
    """Reachable-but-garbled must read differently from plain unreachable: the
    first names a config/wiring problem with the agent's response, the second
    is a plain connectivity fact."""
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(
            return_value=httpx.Response(200, json={"nonsense": True})
        )
        response = TestClient(_with_agent()).get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["checks"]["agent"] == {
        "status": "unhealthy",
        "detail": "agent service health payload is not understood",
    }


def _registry_with_backends(
    monkeypatch: pytest.MonkeyPatch, healths: dict[str, HealthResponse | None]
) -> BackendRegistry:
    from pypsa_app.backend.services.runs import (
        backend_registry as backend_registry_module,
    )

    monkeypatch.setattr(
        backend_registry_module,
        "compute_backend_for",
        lambda row: FakeComputeBackend(health_response=healths[row.name]),
    )
    registry = BackendRegistry()
    for name in healths:
        registry.register(_launcher_row(name))
    return registry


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


def test_snakedispatch_microvm_backend_detail_carries_digest_size_and_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        health_module, "get_cache_service", lambda: SimpleNamespace(ping=lambda: True)
    )
    registry = _registry_with_backends(
        monkeypatch,
        {
            "cluster": HealthResponse(
                status="ok",
                transport=True,
                runtime="microvm",
                image_digest="sha256:abc",
                vm_cpus=4,
                vm_memory_mib=60000,
                max_vms=1,
                host_memory_mib=62560,
            ),
        },
    )
    app = build_authenticated()
    app.state.backend_registry = registry

    body = TestClient(app).get("/health").json()

    assert body["checks"]["snakedispatch"] == {
        "status": "healthy",
        "detail": "cluster=microvm sha256:abc 4c/60000MiB max_vms=1",
    }


def test_snakedispatch_non_microvm_backend_detail_is_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-microvm runtime keeps its plain `name=runtime` detail. Only
    `microvm` gains the digest/size/cap detail."""
    monkeypatch.setattr(
        health_module, "get_cache_service", lambda: SimpleNamespace(ping=lambda: True)
    )
    registry = _registry_with_backends(
        monkeypatch,
        {"cluster": HealthResponse(status="ok", transport=True, runtime="disabled")},
    )
    app = build_authenticated()
    app.state.backend_registry = registry

    body = TestClient(app).get("/health").json()

    assert body["checks"]["snakedispatch"] == {
        "status": "healthy",
        "detail": "cluster=disabled",
    }


def test_snakedispatch_one_degraded_backend_is_unhealthy_naming_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A launcher's own `status: "degraded"` must surface as unhealthy, not
    be silently accepted because its runtime still parses."""
    monkeypatch.setattr(
        health_module, "get_cache_service", lambda: SimpleNamespace(ping=lambda: True)
    )
    registry = _registry_with_backends(
        monkeypatch,
        {
            "cluster": HealthResponse(
                status="degraded", transport=True, runtime="disabled"
            ),
        },
    )
    app = build_authenticated()
    app.state.backend_registry = registry

    body = TestClient(app).get("/health").json()

    assert body["checks"]["snakedispatch"]["status"] == "unhealthy"
    assert "cluster" in body["checks"]["snakedispatch"]["detail"]
    assert body["status"] == "degraded"


class _SlowBackend:
    """A `ComputeBackend` double whose `health()` blocks for `delay` seconds,
    the same way a packet-dropping launcher would hold `HttpComputeBackend`'s
    30s adapter timeout open."""

    def __init__(self, delay: float, health: HealthResponse) -> None:
        self._delay = delay
        self._health = health

    def health(self) -> HealthResponse:
        time.sleep(self._delay)
        return self._health


async def test_snakedispatch_check_times_out_on_a_hanging_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The check must not wait out a stuck backend's own (much longer)
    adapter timeout; it gives up on its own ~3s budget and reports unhealthy.

    Calls `_check_snakedispatch` directly rather than through `TestClient`:
    a `TestClient` request outside a `with` block tears its portal's event
    loop down at the end of every call, and that teardown itself waits for
    any still-running `asyncio.to_thread` worker to finish — which would
    reintroduce, in the test's own wall clock, exactly the multi-second wait
    the fix removes from `/health`'s real response. The route in
    `main.py` awaits this same function, so the seam here is what actually
    decides how long a caller waits.
    """
    monkeypatch.setattr(health_module, "SNAKEDISPATCH_PROBE_TIMEOUT", 0.1)
    from pypsa_app.backend.services.runs import (
        backend_registry as backend_registry_module,
    )

    slow = _SlowBackend(
        2.0, HealthResponse(status="ok", transport=True, runtime="disabled")
    )
    monkeypatch.setattr(
        backend_registry_module, "compute_backend_for", lambda _row: slow
    )
    registry = BackendRegistry()
    registry.register(_launcher_row("cluster"))
    settings = settings_module.Settings(
        mode="server",
        database_url="postgresql://x/y",
        redis_url="redis://localhost:6379/0",
    )

    started = time.monotonic()
    check = await health_module._check_snakedispatch(settings, registry)
    elapsed = time.monotonic() - started

    assert elapsed < 1.0, elapsed
    assert check["status"] == "unhealthy"
    assert "timed out" in check["detail"]


class _RendezvousBackend:
    """A `ComputeBackend` double whose `health()` only answers once every
    sibling probe is in flight at the same time, and reports unreachable when
    they never overlap within `timeout`."""

    def __init__(self, barrier: threading.Barrier, health: HealthResponse) -> None:
        self._barrier = barrier
        self._health = health

    def health(self) -> HealthResponse | None:
        try:
            self._barrier.wait()
        except threading.BrokenBarrierError:
            return None
        return self._health


def test_snakedispatch_check_probes_backends_concurrently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two backends that each answer only while the other is probed at the
    same time must both come back healthy, proving the fan-out runs
    concurrently rather than one backend after the other. A rendezvous rather
    than a wall-clock bound, so a loaded runner cannot flake it."""
    monkeypatch.setattr(health_module, "SNAKEDISPATCH_PROBE_TIMEOUT", 5.0)
    monkeypatch.setattr(
        health_module, "get_cache_service", lambda: SimpleNamespace(ping=lambda: True)
    )
    from pypsa_app.backend.services.runs import (
        backend_registry as backend_registry_module,
    )

    barrier = threading.Barrier(2, timeout=2.0)
    healths = {
        name: _RendezvousBackend(
            barrier, HealthResponse(status="ok", transport=True, runtime="disabled")
        )
        for name in ("a", "b")
    }
    monkeypatch.setattr(
        backend_registry_module, "compute_backend_for", lambda row: healths[row.name]
    )
    registry = BackendRegistry()
    for name in healths:
        registry.register(_launcher_row(name))
    app = build_authenticated()
    app.state.backend_registry = registry

    body = TestClient(app).get("/health").json()

    assert body["checks"]["snakedispatch"]["status"] == "healthy", body


async def test_check_health_runs_prefect_worker_agent_snakedispatch_concurrently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each of these checks carries its own ~3s outbound budget; summing them
    (an unreachable agent stacked on a hanging launcher, say) would overrun
    the compose healthcheck's 5s client. `check_health` must run them
    concurrently, and the published `checks` mapping must still list every
    dependency in the same, deterministic order."""
    delay = 0.3

    async def _fast_check(*_args: object, **_kwargs: object) -> health_module.Check:
        return {"status": "healthy", "detail": ""}

    async def _slow_check(*_args: object, **_kwargs: object) -> health_module.Check:
        await asyncio.sleep(delay)
        return {"status": "healthy", "detail": ""}

    monkeypatch.setattr(health_module, "_check_database", _fast_check)
    monkeypatch.setattr(health_module, "_check_prefect", _slow_check)
    monkeypatch.setattr(health_module, "_check_worker", _slow_check)
    monkeypatch.setattr(health_module, "_check_agent", _slow_check)
    monkeypatch.setattr(health_module, "_check_snakedispatch", _slow_check)

    # local mode: `_check_cache` resolves synchronously with no I/O either way.
    settings = settings_module.Settings(mode="local")

    started = time.monotonic()
    report = await health_module.check_health(
        settings, local_prefect=None, backend_registry=BackendRegistry()
    )
    elapsed = time.monotonic() - started

    assert elapsed < delay * 1.8, elapsed
    assert list(report["checks"]) == [
        "database",
        "cache",
        "prefect",
        "worker",
        "agent",
        "snakedispatch",
    ]
