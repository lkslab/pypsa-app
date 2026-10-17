"""`services.runs.spawners`: the shared health payload shape and the boot-time
verification that the agent service's reported runtime matches what this
process is configured to expect.

`probe_agent` never raises, mirroring `ComputeBackend.health()` itself.
`verify_agent_runtime` is the one function that can, and only for a real
mismatch, never for an agent that simply isn't reachable yet.
"""

from collections.abc import Iterator

import httpx
import pytest
import respx

from pypsa_app.backend.observability.health import PROBE_TIMEOUT, Check
from pypsa_app.backend.services.agent import endpoint
from pypsa_app.backend.services.runs.spawners import (
    AgentProbe,
    SpawnerHealth,
    SpawnerMismatchError,
    probe_agent,
    verify_agent_runtime,
)
from pypsa_app.backend.settings import Settings
from tests.helpers.settings import settings_override

AGENT_URL = "http://agent:9000"


@pytest.fixture(autouse=True)
def _agent_endpoint() -> Iterator[None]:
    endpoint.configure(AGENT_URL)
    yield
    endpoint.reset()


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


# --- probe_agent -----------------------------------------------------------------


async def test_probe_agent_parses_a_reachable_payload() -> None:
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
        probe = await probe_agent()

    assert probe.reachable is True
    assert probe.health == SpawnerHealth(status="ok", runtime="unsafe-process")
    assert probe.error == ""


async def test_probe_agent_goes_through_the_endpoint(agent_asgi: None) -> None:
    probe = await probe_agent()

    assert probe.reachable is True
    assert probe.health is not None
    assert probe.health.runtime == "unsafe-process"


async def test_probe_agent_unconfigured_is_unreachable() -> None:
    endpoint.reset()
    probe = await probe_agent()

    assert probe.reachable is False
    assert "not running" in probe.error


async def test_probe_agent_connect_error_is_unreachable() -> None:
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(side_effect=httpx.ConnectError("refused"))
        probe = await probe_agent()

    assert probe.reachable is False
    assert probe.health is None
    assert probe.error != ""


async def test_probe_agent_unparseable_payload_reports_no_health() -> None:
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(
            return_value=httpx.Response(200, json={"nonsense": True})
        )
        probe = await probe_agent()

    assert probe.reachable is True
    assert probe.health is None
    assert probe.error != ""


async def test_probe_agent_non_json_body_reports_no_health() -> None:
    """A 200 with a non-JSON body (`response.json()` raising a bare
    `json.JSONDecodeError`, not a pydantic `ValidationError`) must still come
    back as a value, never propagate out of `probe_agent`."""
    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(
            return_value=httpx.Response(200, text="not json at all")
        )
        probe = await probe_agent()

    assert probe.reachable is True
    assert probe.health is None
    assert probe.error != ""


# --- verify_agent_runtime --------------------------------------------------------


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


# --- AgentProbe --------------------------------------------------------------


def _probe_settings(runtime: str) -> None:
    settings_override(
        mode="server",
        database_url="postgresql://x/y",
        redis_url="redis://localhost:6379/0",
        agent_service_url=AGENT_URL,
        agent_service_secret="s",
        agent_app_url="http://api:8000",
        agent_exec_runtime=runtime,
    )


@pytest.mark.parametrize(
    ("expected", "reply", "check"),
    [
        (
            "unsafe-process",
            httpx.Response(200, json={"status": "ok", "runtime": "unsafe-process"}),
            {"status": "unconfined", "detail": "unsafe-process"},
        ),
        (
            "microvm",
            httpx.Response(200, json={"status": "ok", "runtime": "unsafe-process"}),
            {
                "status": "unhealthy",
                "detail": (
                    "agent reports runtime unsafe-process, AGENT_EXEC_RUNTIME=microvm"
                ),
            },
        ),
        (
            "microvm",
            httpx.Response(
                200,
                json={"status": "ok", "runtime": "microvm", "image_digest": "sha256:a"},
            ),
            {"status": "healthy", "detail": "microvm sha256:a"},
        ),
        (
            "microvm",
            httpx.Response(
                200, json={"status": "ok", "runtime": "microvm", "image_digest": None}
            ),
            {
                "status": "unhealthy",
                "detail": "microvm runtime reports no image digest",
            },
        ),
        (
            "disabled",
            httpx.Response(200, json={"status": "ok", "runtime": "disabled"}),
            {"status": "healthy", "detail": "disabled"},
        ),
        (
            "disabled",
            httpx.Response(200, json={"nonsense": True}),
            {
                "status": "unhealthy",
                "detail": "agent service health payload is not understood",
            },
        ),
        (
            "disabled",
            httpx.ConnectError("refused"),
            {"status": "unhealthy", "detail": "agent service unreachable"},
        ),
        (
            "disabled",
            httpx.ReadTimeout("stalled"),
            {"status": "unhealthy", "detail": "agent service unreachable"},
        ),
    ],
    ids=[
        "unsafe-process",
        "mismatch",
        "microvm-digest",
        "microvm-no-digest",
        "disabled",
        "garbled",
        "unreachable",
        "stalled",
    ],
)
async def test_agent_probe_outcomes(
    expected: str, reply: httpx.Response | Exception, check: Check
) -> None:
    _probe_settings(expected)
    with respx.mock:
        route = respx.get(f"{AGENT_URL}/health")
        if isinstance(reply, Exception):
            route.mock(side_effect=reply)
        else:
            route.mock(return_value=reply)
        result = await AgentProbe().check()

    assert AgentProbe.name == "agent"
    assert result == check


async def test_agent_probe_times_out_inside_the_probe_budget() -> None:
    """The client gives up before `_guarded` does, so its own error is reported."""
    _probe_settings("disabled")
    seen: list[dict[str, float | None]] = []

    def stall(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions["timeout"])
        raise httpx.ReadTimeout("stalled", request=request)

    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(side_effect=stall)
        await AgentProbe().check()

    assert all(t < PROBE_TIMEOUT for t in seen[0].values() if t is not None)
