"""`services.runs.exec_host`: the exec-host probe and the boot-time check that
its reported runtime matches `EXEC_RUNTIME`.

`probe_exec_host` never raises, mirroring `ComputeBackend.health()` itself.
`verify_exec_host_runtime` is the one function that can, and only for a real
mismatch, never for an exec host that simply isn't reachable yet.
"""

import httpx
import pytest
import respx

from pypsa_app.backend.services.runs.exec_host import (
    ExecHostMismatchError,
    probe_exec_host,
    verify_exec_host_runtime,
)
from pypsa_app.backend.settings import Settings
from runner.models import HealthResponse

EXEC_HOST_URL = "http://exec-host:8000"


def _server_settings(**overrides: object) -> Settings:
    return Settings(
        mode="server",
        database_url="postgresql://x/y",
        redis_url="redis://localhost:6379/0",
        exec_host_url=EXEC_HOST_URL,
        exec_host_secret="s" * 16,
        **overrides,
    )


def _health(**fields: object) -> httpx.Response:
    return httpx.Response(200, json={"status": "ok", "transport": True} | fields)


# --- probe_exec_host -------------------------------------------------------------


async def test_probe_parses_a_reachable_payload() -> None:
    with respx.mock:
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            return_value=_health(runtime="unsafe-process")
        )
        probe = await probe_exec_host(_server_settings(exec_runtime="unsafe-process"))

    assert probe.reachable is True
    assert probe.health == HealthResponse(
        status="ok", transport=True, runtime="unsafe-process"
    )
    assert probe.error == ""


async def test_probe_without_exec_host_url_is_unreachable() -> None:
    probe = await probe_exec_host(Settings(mode="local"))

    assert probe.reachable is False
    assert "EXEC_HOST_URL" in probe.error


async def test_probe_connect_error_is_unreachable() -> None:
    with respx.mock:
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            side_effect=httpx.ConnectError("refused")
        )
        probe = await probe_exec_host(_server_settings(exec_runtime="unsafe-process"))

    assert probe.reachable is False
    assert probe.health is None
    assert probe.error != ""


async def test_probe_unparseable_payload_reports_no_health() -> None:
    with respx.mock:
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            return_value=httpx.Response(200, json={"nonsense": True})
        )
        probe = await probe_exec_host(_server_settings(exec_runtime="unsafe-process"))

    assert probe.reachable is True
    assert probe.health is None
    assert probe.error != ""


async def test_probe_non_json_body_reports_no_health() -> None:
    """A 200 with a non-JSON body must still come back as a value."""
    with respx.mock:
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            return_value=httpx.Response(200, text="not json at all")
        )
        probe = await probe_exec_host(_server_settings(exec_runtime="unsafe-process"))

    assert probe.reachable is True
    assert probe.health is None
    assert probe.error != ""


# --- verify_exec_host_runtime ----------------------------------------------------


async def test_verify_noop_without_an_exec_host() -> None:
    settings = Settings(
        mode="server",
        database_url="postgresql://x/y",
        redis_url="redis://localhost:6379/0",
    )
    assert settings.exec_host_url is None

    await verify_exec_host_runtime(settings)


async def test_verify_noop_when_runs_and_assistant_are_off() -> None:
    """The health check skips here, so the boot guard must not probe either."""
    settings = _server_settings(exec_runtime="disabled")
    assert not settings.exec_active
    assert not settings.agent_enabled

    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(f"{EXEC_HOST_URL}/health").mock(
            return_value=_health(runtime="microvm", image_digest="sha256:x")
        )
        await verify_exec_host_runtime(settings)

    assert not route.called


async def test_verify_noop_in_local_mode() -> None:
    await verify_exec_host_runtime(Settings(mode="local"))


async def test_verify_unreachable_only_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = _server_settings(exec_runtime="unsafe-process")
    with respx.mock, caplog.at_level("WARNING"):
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            side_effect=httpx.ConnectError("refused")
        )
        await verify_exec_host_runtime(settings)

    assert "unreachable" in caplog.text.lower()


async def test_verify_raises_on_unparseable_payload() -> None:
    settings = _server_settings(exec_runtime="unsafe-process")
    with respx.mock:
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            return_value=httpx.Response(200, json={"nonsense": True})
        )
        with pytest.raises(ExecHostMismatchError, match="not understood"):
            await verify_exec_host_runtime(settings)


async def test_verify_raises_on_mismatch() -> None:
    settings = _server_settings(exec_runtime="unsafe-process")
    with respx.mock:
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            return_value=_health(runtime="disabled")
        )
        with pytest.raises(ExecHostMismatchError) as exc_info:
            await verify_exec_host_runtime(settings)

    message = str(exc_info.value)
    assert "unsafe-process" in message
    assert "disabled" in message


async def test_verify_raises_on_microvm_without_digest() -> None:
    settings = _server_settings(exec_runtime="microvm")
    with respx.mock:
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            return_value=_health(runtime="microvm", image_digest=None)
        )
        with pytest.raises(ExecHostMismatchError, match="digest"):
            await verify_exec_host_runtime(settings)


async def test_verify_passes_on_a_matching_report() -> None:
    settings = _server_settings(exec_runtime="microvm")
    with respx.mock:
        respx.get(f"{EXEC_HOST_URL}/health").mock(
            return_value=_health(runtime="microvm", image_digest="sha256:abc")
        )
        await verify_exec_host_runtime(settings)
