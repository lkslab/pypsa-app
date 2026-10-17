"""The deep health endpoint, one check per dependency rather than one blob.

HTTP seam over the app builders, since what matters is what a caller
actually receives, the JSON shape and the status code, not the internal
report type. Prefect is never live, the worker check gets a fake
`get_client`, the prefect check gets `respx`.
"""

import asyncio
import re
import time
from collections.abc import AsyncIterator, Iterator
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
from pypsa_app.backend.services.agent import endpoint
from tests.test_app_wiring import build
from tests.test_app_wiring import build_authenticated as _build_authenticated

PREFECT_URL = "http://prefect:4200/api"
AGENT_URL = "http://agent:9000"
EXEC_HOST_URL = "http://exec-host:8000"


@pytest.fixture(autouse=True)
def _isolated_database(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The database check reads the process-global settings, same as the rest
    of the app. Point it at a private sqlite file so the test doesn't depend
    on whatever the real data directory holds."""
    monkeypatch.setattr(
        settings_module.settings, "database_url", f"sqlite:///{tmp_path}/health.db"
    )


@pytest.fixture(autouse=True)
def _agent_endpoint() -> Iterator[None]:
    endpoint.configure(AGENT_URL)
    yield
    endpoint.reset()


def build_authenticated(**overrides: object) -> Any:
    """The app's settings are the process-global ones, so the server-mode
    postgres URL the build installs must give way to the private sqlite file."""
    sqlite_url = settings_module.settings.database_url
    app = _build_authenticated(**overrides)
    settings_module.settings.database_url = sqlite_url
    return app


def _with_backend(tmp_path: Path, **overrides: object) -> Any:
    backends_path = tmp_path / "backends.yaml"
    backends_path.write_text(
        "backends:\n"
        "  - name: cluster\n"
        "    type: slurm-ssh\n"
        "    host: cluster.invalid\n"
        "    user: runner\n"
        "    key_path: /keys/id_ed25519\n"
        "    known_hosts: /keys/known_hosts\n"
        "    remote_root: /scratch/pypsa-app\n"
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
    assert checks["exec_host"] == {"status": "healthy", "detail": "unsafe-process"}
    assert body["status"] == "degraded"

    app.state.local_prefect = SimpleNamespace(is_serving=True)
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(
            return_value=httpx.Response(200, json={"status": "ok"})
        )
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


# --- agent / runs -----------------------------------------------------


def test_local_health_probes_agent_and_reports_unreachable() -> None:
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(side_effect=httpx.ConnectError("refused"))
        body = TestClient(build()).get("/health").json()

    assert body["checks"]["agent"] == {
        "status": "unhealthy",
        "detail": "agent service unreachable",
    }
    assert body["status"] == "degraded"


def test_local_health_agent_is_healthy_on_a_reachable_ok() -> None:
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(
            return_value=httpx.Response(200, json={"status": "ok"})
        )
        body = TestClient(build()).get("/health").json()

    assert body["checks"]["agent"] == {"status": "healthy", "detail": ""}


@pytest.fixture
def prefect_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    """Runs enabled by `EXEC_RUNTIME` turn the prefect and worker checks on;
    these tests are about the exec host only."""

    async def _skipped(*_args: object, **_kwargs: object) -> health_module.Check:
        return {"status": "skipped", "detail": ""}

    monkeypatch.setattr(health_module, "_check_prefect", _skipped)
    monkeypatch.setattr(health_module, "_check_worker", _skipped)


def _with_agent(**overrides: object) -> Any:
    # No backends_file/prefect_api_url, so runs stay disabled, the
    # prefect/worker checks are skipped, and this test only has the agent
    # and exec-host probes to mock.
    return build_authenticated(
        agent_service_url=AGENT_URL,
        agent_service_secret="s",
        agent_app_url="http://api:8000",
        exec_host_url=EXEC_HOST_URL,
        exec_host_secret="s" * 16,
        **overrides,
    )


def _exec_host_health(**fields: object) -> httpx.Response:
    return httpx.Response(200, json={"status": "ok", "transport": True} | fields)


@pytest.mark.usefixtures("prefect_skipped")
def test_agent_ok_payload_is_healthy_overall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        health_module, "get_cache_service", lambda: SimpleNamespace(ping=lambda: True)
    )
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(
            return_value=httpx.Response(200, json={"status": "ok"})
        )
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            return_value=_exec_host_health(runtime="unsafe-process")
        )
        app = _with_agent(exec_runtime="unsafe-process")
        response = TestClient(app).get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["checks"]["agent"] == {"status": "healthy", "detail": ""}
    assert body["checks"]["exec_host"] == {
        "status": "unconfined",
        "detail": "unsafe-process",
    }
    assert body["status"] == "healthy"


def test_agent_unreachable_is_unhealthy_and_degrades_overall() -> None:
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(side_effect=httpx.ConnectError("refused"))
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            return_value=_exec_host_health(runtime="disabled")
        )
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
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            return_value=_exec_host_health(runtime="disabled")
        )
        response = TestClient(_with_agent()).get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["checks"]["agent"] == {
        "status": "unhealthy",
        "detail": "agent service health payload is not understood",
    }


# --- exec host --------------------------------------------------------------


def _exec_check(**overrides: object) -> Any:
    """`checks["exec_host"]` of a server app with only the exec host mocked."""
    app = build_authenticated(
        exec_host_url=EXEC_HOST_URL, exec_host_secret="s" * 16, **overrides
    )
    return TestClient(app).get("/health").json()


def test_exec_host_check_is_skipped_with_runs_and_agent_off() -> None:
    body = TestClient(build_authenticated()).get("/health").json()

    assert body["checks"]["exec_host"] == {"status": "skipped", "detail": ""}


@pytest.mark.usefixtures("prefect_skipped")
def test_exec_host_unreachable_is_unhealthy_and_degrades_overall() -> None:
    with respx.mock:
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            side_effect=httpx.ConnectError("refused")
        )
        body = _exec_check(exec_runtime="unsafe-process")

    assert body["checks"]["exec_host"] == {
        "status": "unhealthy",
        "detail": "exec host unreachable",
    }
    assert body["status"] == "degraded"


@pytest.mark.usefixtures("prefect_skipped")
def test_exec_host_runtime_mismatch_is_unhealthy() -> None:
    with respx.mock:
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            return_value=_exec_host_health(runtime="unsafe-process")
        )
        body = _exec_check(exec_runtime="microvm")

    assert body["checks"]["exec_host"] == {
        "status": "unhealthy",
        "detail": "exec host reports runtime unsafe-process, EXEC_RUNTIME=microvm",
    }
    assert body["status"] == "degraded"


@pytest.mark.usefixtures("prefect_skipped")
def test_exec_host_unsafe_process_is_unconfined_and_never_degrades() -> None:
    with respx.mock:
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            return_value=_exec_host_health(runtime="unsafe-process")
        )
        body = _exec_check(exec_runtime="unsafe-process")

    assert body["checks"]["exec_host"] == {
        "status": "unconfined",
        "detail": "unsafe-process",
    }


@pytest.mark.usefixtures("prefect_skipped")
def test_exec_host_microvm_with_digest_is_healthy() -> None:
    with respx.mock:
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            return_value=_exec_host_health(runtime="microvm", image_digest="sha256:abc")
        )
        body = _exec_check(exec_runtime="microvm")

    assert body["checks"]["exec_host"] == {
        "status": "healthy",
        "detail": "microvm sha256:abc",
    }


@pytest.mark.usefixtures("prefect_skipped")
def test_exec_host_microvm_without_digest_is_unhealthy() -> None:
    """`verify_exec_host_runtime` refuses to boot on this at startup; the
    ongoing `/health` check must not quietly accept it once running."""
    with respx.mock:
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            return_value=_exec_host_health(runtime="microvm", image_digest=None)
        )
        body = _exec_check(exec_runtime="microvm")

    check = body["checks"]["exec_host"]
    assert check["status"] == "unhealthy"
    assert "digest" in check["detail"]
    assert body["status"] == "degraded"


@pytest.mark.usefixtures("prefect_skipped")
def test_exec_host_unparseable_payload_is_unhealthy() -> None:
    with respx.mock:
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            return_value=httpx.Response(200, json={"nonsense": True})
        )
        body = _exec_check(exec_runtime="unsafe-process")

    assert body["checks"]["exec_host"] == {
        "status": "unhealthy",
        "detail": "exec host health payload is not understood",
    }


def test_server_health_exec_host_check_does_not_degrade_a_healthy_stack(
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
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            return_value=_exec_host_health(runtime="unsafe-process")
        )
        response = TestClient(
            _with_backend(
                tmp_path,
                exec_runtime="unsafe-process",
                exec_host_url=EXEC_HOST_URL,
                exec_host_secret="s" * 16,
            )
        ).get("/health")

    body = response.json()
    assert body["checks"]["exec_host"]["status"] == "unconfined"
    assert body["status"] == "healthy"


async def test_check_health_runs_prefect_worker_agent_concurrently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each of these checks carries its own ~3s outbound budget; summing them
    (an unreachable agent stacked on a hanging worker probe, say) would
    overrun the compose healthcheck's 5s client. `check_health` must run them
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
    monkeypatch.setattr(health_module, "_check_exec_host", _slow_check)

    # local mode: `_check_cache` resolves synchronously with
    # no I/O either way.
    settings = settings_module.Settings(mode="local")

    started = time.monotonic()
    report = await health_module.check_health(settings, local_prefect=None)
    elapsed = time.monotonic() - started

    assert elapsed < delay * 1.8, elapsed
    assert list(report["checks"]) == [
        "database",
        "cache",
        "prefect",
        "worker",
        "agent",
        "exec_host",
    ]
