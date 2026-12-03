"""The `services.runs.exec_host` probe and the boot-time runtime check."""

from pathlib import Path

import httpx
import pytest
import respx

from pypsa_app.backend.observability.health import Check
from pypsa_app.backend.services.runs.exec_host import (
    ExecHostHealthProbe,
    ExecHostMismatchError,
    probe_exec_host,
    verify_exec_host_runtime,
)
from pypsa_app.backend.settings import Settings
from runner.models import HealthResponse
from tests.support.pixi import write_fake_pixi
from tests.support.settings import BUCKET_SETTINGS, settings_override

EXEC_HOST_URL = "http://exec-host:8000"


def _server_settings(**overrides: object) -> Settings:
    return Settings(
        mode="server",
        **BUCKET_SETTINGS,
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
    """A 200 with a non-JSON body reports no health."""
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
        **BUCKET_SETTINGS,
        database_url="postgresql://x/y",
        redis_url="redis://localhost:6379/0",
    )
    assert settings.exec_host_url is None

    await verify_exec_host_runtime(settings)


async def test_verify_noop_when_exec_is_disabled() -> None:
    """The health check skips here, so the boot guard does not probe."""
    settings = _server_settings(exec_runtime="disabled")
    assert not settings.exec_active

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


# --- ExecHostHealthProbe ---------------------------------------------------------


def _probe_settings(runtime: str) -> None:
    settings_override(
        mode="server",
        database_url="postgresql://x/y",
        redis_url="redis://localhost:6379/0",
        exec_host_url=EXEC_HOST_URL,
        exec_host_secret="s" * 16,
        exec_runtime=runtime,
    )


@pytest.mark.parametrize(
    ("expected", "reply", "check"),
    [
        (
            "unsafe-process",
            _health(runtime="unsafe-process"),
            {"status": "unconfined", "detail": "unsafe-process"},
        ),
        (
            "microvm",
            _health(runtime="unsafe-process"),
            {
                "status": "unhealthy",
                "detail": (
                    "exec host reports runtime unsafe-process, EXEC_RUNTIME=microvm"
                ),
            },
        ),
        (
            "microvm",
            _health(runtime="microvm", image_digest="sha256:abc"),
            {"status": "healthy", "detail": "microvm sha256:abc"},
        ),
        (
            "microvm",
            _health(runtime="microvm", image_digest=None),
            {
                "status": "unhealthy",
                "detail": "microvm runtime reports no image digest",
            },
        ),
        (
            "unsafe-process",
            httpx.Response(200, json={"nonsense": True}),
            {
                "status": "unhealthy",
                "detail": "exec host health payload is not understood",
            },
        ),
        (
            "unsafe-process",
            httpx.ConnectError("refused"),
            {"status": "unhealthy", "detail": "exec host unreachable"},
        ),
    ],
    ids=[
        "unsafe-process",
        "mismatch",
        "microvm-digest",
        "microvm-no-digest",
        "garbled",
        "unreachable",
    ],
)
async def test_health_probe_outcomes(
    expected: str, reply: httpx.Response | Exception, check: Check
) -> None:
    _probe_settings(expected)
    with respx.mock:
        route = respx.get(f"{EXEC_HOST_URL}/health")
        if isinstance(reply, Exception):
            route.mock(side_effect=reply)
        else:
            route.mock(return_value=reply)
        result = await ExecHostHealthProbe().check()

    assert ExecHostHealthProbe.name == "exec_host"
    assert result == check


async def test_health_probe_without_exec_host_url_is_unsafe_process(
    tmp_path: Path,
) -> None:
    settings_override(mode="local", pixi_path=str(write_fake_pixi(tmp_path)))

    assert await ExecHostHealthProbe().check() == {
        "status": "healthy",
        "detail": "unsafe-process",
    }


async def test_health_probe_without_pixi_is_unhealthy(tmp_path: Path) -> None:
    missing = str(tmp_path / "no-pixi")
    settings_override(mode="local", pixi_path=missing)

    assert await ExecHostHealthProbe().check() == {
        "status": "unhealthy",
        "detail": f"pixi not found (PIXI_PATH={missing})",
    }
