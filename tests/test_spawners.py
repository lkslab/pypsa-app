"""`services.runs.spawners`: the shared health payload shape and the boot-time
verification that the agent service's reported runtime matches what this
process is configured to expect.

`probe_launcher`/`probe_agent` never raise, mirroring `ComputeBackend.health()`
itself; `verify_agent_runtime` is the one function that can, and only for a
real mismatch, never for an agent that simply isn't reachable yet.
"""

import uuid

import httpx
import pytest
import respx

from pypsa_app.backend.models import BackendType, SnakedispatchBackend
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.backend.services.runs.spawners import (
    SpawnerHealth,
    SpawnerMismatchError,
    probe_agent,
    probe_launcher,
    verify_agent_runtime,
    verify_launcher_runtimes,
)
from pypsa_app.backend.settings import Settings
from snakedispatch.models import HealthResponse
from tests.helpers.compute import FakeComputeBackend

AGENT_URL = "http://agent:9000"


def _server_settings(**overrides: object) -> Settings:
    return Settings(
        mode="server",
        database_url="postgresql://x/y",
        redis_url="redis://localhost:6379/0",
        agent_service_url=AGENT_URL,
        agent_service_secret="s",
        agent_app_url="http://api:8000",
        **overrides,
    )


def _registry_with(
    monkeypatch: pytest.MonkeyPatch, name: str, health: HealthResponse | None
) -> BackendRegistry:
    from pypsa_app.backend.services.runs import (
        backend_registry as backend_registry_module,
    )

    monkeypatch.setattr(
        backend_registry_module,
        "compute_backend_for",
        lambda _row: FakeComputeBackend(health_response=health),
    )
    registry = BackendRegistry()
    row = SnakedispatchBackend(
        id=uuid.uuid4(),
        name=name,
        type=BackendType.LAUNCHER,
        url=f"http://{name}.invalid",
    )
    registry.register(row)
    return registry


# --- probe_launcher ------------------------------------------------------------


def test_probe_launcher_wraps_a_reported_health() -> None:
    health = HealthResponse(
        status="ok", transport=True, runtime="microvm", image_digest="sha256:abc"
    )
    probe = probe_launcher(FakeComputeBackend(health_response=health))

    assert probe.reachable is True
    assert probe.health == SpawnerHealth(
        status="ok", runtime="microvm", image_digest="sha256:abc"
    )
    assert probe.error == ""


def test_probe_launcher_none_is_unreachable() -> None:
    probe = probe_launcher(FakeComputeBackend(health_response=None))

    assert probe.reachable is False
    assert probe.health is None
    assert probe.error != ""


# --- probe_agent -----------------------------------------------------------------


async def test_probe_agent_parses_a_reachable_payload() -> None:
    settings = _server_settings()
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(
            return_value=httpx.Response(
                200,
                json={
                    "status": "ok",
                    "runtime": "unsafe-process",
                    "image_digest": None,
                    "kvm_available": None,
                },
            )
        )
        probe = await probe_agent(settings)

    assert probe.reachable is True
    assert probe.health == SpawnerHealth(status="ok", runtime="unsafe-process")
    assert probe.error == ""


async def test_probe_agent_connect_error_is_unreachable() -> None:
    settings = _server_settings()
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(side_effect=httpx.ConnectError("refused"))
        probe = await probe_agent(settings)

    assert probe.reachable is False
    assert probe.health is None
    assert probe.error != ""


async def test_probe_agent_unparseable_payload_reports_no_health() -> None:
    settings = _server_settings()
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(
            return_value=httpx.Response(200, json={"nonsense": True})
        )
        probe = await probe_agent(settings)

    assert probe.reachable is True
    assert probe.health is None
    assert probe.error != ""


async def test_probe_agent_non_json_body_reports_no_health() -> None:
    """A 200 with a non-JSON body (`response.json()` raising a bare
    `json.JSONDecodeError`, not a pydantic `ValidationError`) must still come
    back as a value, never propagate out of `probe_agent`."""
    settings = _server_settings()
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(
            return_value=httpx.Response(200, text="not json at all")
        )
        probe = await probe_agent(settings)

    assert probe.reachable is True
    assert probe.health is None
    assert probe.error != ""


# --- verify_agent_runtime --------------------------------------------------------


async def test_verify_agent_runtime_noop_in_local_mode() -> None:
    settings = Settings(mode="local")
    # No respx mock installed at all: a request would raise, proving none is made.
    await verify_agent_runtime(settings)


async def test_verify_agent_runtime_noop_when_agent_not_enabled() -> None:
    settings = Settings(
        mode="server",
        database_url="postgresql://x/y",
        redis_url="redis://localhost:6379/0",
    )
    assert settings.agent_enabled is False

    await verify_agent_runtime(settings)


async def test_verify_agent_runtime_unreachable_only_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = _server_settings(agent_exec_runtime="unsafe-process")
    with (
        respx.mock,
        caplog.at_level("WARNING"),
    ):
        respx.get(f"{AGENT_URL}/health").mock(side_effect=httpx.ConnectError("refused"))
        await verify_agent_runtime(settings)

    assert "unreachable" in caplog.text.lower() or "refused" in caplog.text.lower()


async def test_verify_agent_runtime_raises_on_unparseable_payload() -> None:
    settings = _server_settings(agent_exec_runtime="unsafe-process")
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(
            return_value=httpx.Response(200, json={"nonsense": True})
        )
        with pytest.raises(SpawnerMismatchError, match="not understood"):
            await verify_agent_runtime(settings)


async def test_verify_agent_runtime_raises_on_mismatch() -> None:
    settings = _server_settings(agent_exec_runtime="unsafe-process")
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(
            return_value=httpx.Response(
                200, json={"status": "ok", "runtime": "disabled"}
            )
        )
        with pytest.raises(SpawnerMismatchError) as exc_info:
            await verify_agent_runtime(settings)

    message = str(exc_info.value)
    assert "unsafe-process" in message
    assert "disabled" in message


async def test_verify_agent_runtime_raises_on_microvm_without_digest() -> None:
    settings = _server_settings(agent_exec_runtime="microvm")
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(
            return_value=httpx.Response(
                200,
                json={"status": "ok", "runtime": "microvm", "image_digest": None},
            )
        )
        with pytest.raises(SpawnerMismatchError):
            await verify_agent_runtime(settings)


async def test_verify_agent_runtime_passes_on_a_matching_report() -> None:
    settings = _server_settings(agent_exec_runtime="microvm")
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
        await verify_agent_runtime(settings)


# --- verify_launcher_runtimes ------------------------------------------------


def _microvm_health(
    *, max_vms: int, vm_memory_mib: int, host_memory_mib: int, vm_cpus: int = 4
) -> HealthResponse:
    return HealthResponse(
        status="ok",
        transport=True,
        runtime="microvm",
        image_digest="sha256:abc",
        vm_cpus=vm_cpus,
        vm_memory_mib=vm_memory_mib,
        max_vms=max_vms,
        host_memory_mib=host_memory_mib,
    )


def test_verify_launcher_runtimes_noop_in_local_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(mode="local")
    # A backend is registered, but local mode never even inspects the
    # registry; an unreachable-backend warning would prove it did.
    registry = _registry_with(monkeypatch, "cluster", None)
    verify_launcher_runtimes(settings, registry)


def test_verify_launcher_runtimes_noop_without_backends() -> None:
    settings = _server_settings()
    verify_launcher_runtimes(settings, BackendRegistry())


def test_verify_launcher_runtimes_unreachable_only_warns(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _server_settings()
    registry = _registry_with(monkeypatch, "cluster", None)

    with caplog.at_level("WARNING"):
        verify_launcher_runtimes(settings, registry)

    assert "cluster" in caplog.text


def test_verify_launcher_runtimes_logs_connected_for_non_microvm_runtime(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Folded from the old `probe_backends` pass: every backend gets a
    connected/degraded log regardless of runtime, not only `microvm` ones.
    """
    settings = _server_settings()
    health = HealthResponse(status="ok", transport=True, runtime="unsafe-process")
    registry = _registry_with(monkeypatch, "cluster", health)

    with caplog.at_level("INFO"):
        verify_launcher_runtimes(settings, registry)

    assert "cluster" in caplog.text
    assert "unsafe-process" in caplog.text


def test_verify_launcher_runtimes_warns_on_degraded_status(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _server_settings()
    health = HealthResponse(status="degraded", transport=True, runtime="unsafe-process")
    registry = _registry_with(monkeypatch, "cluster", health)

    with caplog.at_level("WARNING"):
        verify_launcher_runtimes(settings, registry)

    assert "degraded" in caplog.text
    assert "cluster" in caplog.text


def test_verify_launcher_runtimes_raises_on_microvm_without_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _server_settings()
    health = HealthResponse(status="ok", transport=True, runtime="microvm")
    registry = _registry_with(monkeypatch, "cluster", health)

    with pytest.raises(
        SpawnerMismatchError,
        match="Compute backend cluster reports runtime microvm with no image digest",
    ):
        verify_launcher_runtimes(settings, registry)


def test_verify_launcher_runtimes_passes_within_capacity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _server_settings(run_vm_slots=1)
    health = _microvm_health(max_vms=1, vm_memory_mib=60000, host_memory_mib=62560)
    registry = _registry_with(monkeypatch, "cluster", health)

    verify_launcher_runtimes(settings, registry)


def test_verify_launcher_runtimes_raises_on_slots_exceeding_max_vms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _server_settings(run_vm_slots=2)
    health = _microvm_health(max_vms=1, vm_memory_mib=60000, host_memory_mib=62560)
    registry = _registry_with(monkeypatch, "cluster", health)

    with pytest.raises(
        SpawnerMismatchError,
        match=(
            "RUN_VM_SLOTS=2 exceeds the hard cap max_vms=1 of compute backend cluster"
        ),
    ):
        verify_launcher_runtimes(settings, registry)


def test_verify_launcher_runtimes_raises_on_missing_max_vms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _server_settings(run_vm_slots=1)
    health = HealthResponse(
        status="ok",
        transport=True,
        runtime="microvm",
        image_digest="sha256:abc",
        vm_memory_mib=60000,
        host_memory_mib=62560,
    )
    registry = _registry_with(monkeypatch, "cluster", health)

    with pytest.raises(
        SpawnerMismatchError,
        match="Compute backend cluster reports runtime microvm with no max_vms",
    ):
        verify_launcher_runtimes(settings, registry)


def test_verify_launcher_runtimes_raises_on_missing_memory_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _server_settings(run_vm_slots=1)
    health = HealthResponse(
        status="ok",
        transport=True,
        runtime="microvm",
        image_digest="sha256:abc",
        max_vms=4,
    )
    registry = _registry_with(monkeypatch, "cluster", health)

    with pytest.raises(
        SpawnerMismatchError,
        match=(
            "Compute backend cluster reports runtime microvm with no "
            "vm_memory_mib/host_memory_mib"
        ),
    ):
        verify_launcher_runtimes(settings, registry)


def test_verify_launcher_runtimes_raises_on_memory_headroom(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _server_settings(run_vm_slots=2)
    health = _microvm_health(max_vms=4, vm_memory_mib=60000, host_memory_mib=62560)
    registry = _registry_with(monkeypatch, "cluster", health)

    with pytest.raises(
        SpawnerMismatchError,
        match=(
            r"RUN_VM_SLOTS=2 x 60000 MiB exceeds 62560 MiB minus 3072 MiB headroom "
            r"on compute backend cluster"
        ),
    ):
        verify_launcher_runtimes(settings, registry)
