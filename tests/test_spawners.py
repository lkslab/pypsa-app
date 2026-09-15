"""`services.spawners`: the shared health payload shape and the boot-time
verification that the agent service's reported runtime matches what this
process is configured to expect.

`probe_launcher`/`probe_agent` never raise, mirroring `ComputeBackend.health()`
itself; `verify_agent_runtime` is the one function that can, and only for a
real mismatch, never for an agent that simply isn't reachable yet.
"""

import httpx
import pytest
import respx

from pypsa_app.backend.services.spawners import (
    SpawnerHealth,
    SpawnerMismatchError,
    probe_agent,
    probe_launcher,
    verify_agent_runtime,
)
from pypsa_app.backend.settings import Settings
from snakedispatch.models import HealthResponse

AGENT_URL = "http://agent:9000"


class _StubBackend:
    def __init__(self, health: HealthResponse | None) -> None:
        self._health = health

    def health(self) -> HealthResponse | None:
        return self._health


def _server_settings(**overrides: object) -> Settings:
    return Settings(
        mode="server",
        database_url="postgresql://x/y",
        redis_url="redis://localhost:6379/0",
        agent_service_url=AGENT_URL,
        agent_service_secret="s",
        **overrides,
    )


# --- probe_launcher ------------------------------------------------------------


def test_probe_launcher_wraps_a_reported_health() -> None:
    health = HealthResponse(
        status="ok", transport=True, runtime="microvm", image_digest="sha256:abc"
    )
    probe = probe_launcher(_StubBackend(health))

    assert probe.reachable is True
    assert probe.health == SpawnerHealth(
        status="ok", runtime="microvm", image_digest="sha256:abc"
    )
    assert probe.error == ""


def test_probe_launcher_none_is_unreachable() -> None:
    probe = probe_launcher(_StubBackend(None))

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
