"""`services.agent.endpoint`: configured vs fallback vs refusal, the in-process
ASGI seam, and the agent's parent-pid watchdog."""

import asyncio
import contextlib
from collections.abc import Iterator

import httpx
import pytest
import respx

from pypsa_app.backend.agent.main import watch_parent
from pypsa_app.backend.observability.health import PROBE_TIMEOUT, Check
from pypsa_app.backend.services.agent import endpoint
from pypsa_app.backend.services.agent.errors import AgentServiceError
from pypsa_app.backend.settings import settings

TIMEOUT = httpx.Timeout(5.0)


@pytest.fixture(autouse=True)
def _clean_endpoint() -> Iterator[None]:
    endpoint.reset()
    yield
    endpoint.reset()


def test_unconfigured_without_url_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "agent_service_url", None)
    assert endpoint.is_configured() is False
    with pytest.raises(AgentServiceError) as err:
        endpoint.agent_client(TIMEOUT)
    assert err.value.status_code == 503
    assert "not running" in str(err.value.detail)


def test_unconfigured_falls_back_to_settings_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "agent_service_url", "http://fallback:9000/")
    client = endpoint.agent_client(TIMEOUT)
    assert str(client.base_url) == "http://fallback:9000"
    assert endpoint.is_configured() is False


def test_configure_wins_and_reset_clears(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "agent_service_url", "http://fallback:9000")
    endpoint.configure("http://sub:1234")
    assert endpoint.is_configured() is True
    assert str(endpoint.agent_client(TIMEOUT).base_url) == "http://sub:1234"
    endpoint.reset()
    assert endpoint.is_configured() is False


def test_each_client_gets_a_fresh_transport() -> None:
    made: list[httpx.AsyncBaseTransport] = []

    def factory() -> httpx.AsyncBaseTransport:
        made.append(httpx.MockTransport(lambda _r: httpx.Response(200)))
        return made[-1]

    endpoint.configure("http://agent", factory)
    endpoint.agent_client(TIMEOUT)
    endpoint.agent_client(TIMEOUT)
    assert len(made) == 2
    assert made[0] is not made[1]


async def test_agent_asgi_serves_health(agent_asgi: None) -> None:
    async with endpoint.agent_client(TIMEOUT) as client:
        response = await client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["runtime"] == "unsafe-process"


async def test_watch_parent_exits_once_the_parent_changes() -> None:
    pids = iter([100, 100, 1])
    calls: list[str] = []
    await asyncio.wait_for(
        watch_parent(
            100,
            getppid=lambda: next(pids),
            interval=0,
            on_orphan=lambda: calls.append("orphan"),
            grace=0,
            hard_exit=lambda: calls.append("hard_exit"),
        ),
        timeout=5,
    )
    assert calls == ["orphan", "hard_exit"]


async def test_watch_parent_does_not_force_exit_when_shutdown_cancels_it() -> None:
    calls: list[str] = []
    task = asyncio.create_task(
        watch_parent(
            100,
            getppid=lambda: 1,
            interval=0,
            on_orphan=lambda: calls.append("orphan"),
            grace=60,
            hard_exit=lambda: calls.append("hard_exit"),
        )
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert calls == ["orphan"]


async def test_watch_parent_keeps_polling_while_the_parent_lives() -> None:
    task = asyncio.create_task(
        watch_parent(100, getppid=lambda: 100, interval=0.01, on_orphan=lambda: None)
    )
    await asyncio.sleep(0.05)
    assert not task.done()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


# --- AgentProbe ------------------------------------------------------------------

AGENT_URL = "http://agent:9000"


@pytest.mark.parametrize(
    ("reply", "check"),
    [
        (
            httpx.Response(200, json={"status": "ok"}),
            {"status": "healthy", "detail": ""},
        ),
        (
            httpx.Response(200, json={"nonsense": True}),
            {
                "status": "unhealthy",
                "detail": "agent service health payload is not understood",
            },
        ),
        (
            httpx.Response(503),
            {"status": "unhealthy", "detail": "agent service unreachable"},
        ),
        (
            httpx.ConnectError("refused"),
            {"status": "unhealthy", "detail": "agent service unreachable"},
        ),
    ],
    ids=["ok", "garbled", "http-error", "unreachable"],
)
async def test_agent_probe_outcomes(
    reply: httpx.Response | Exception, check: Check
) -> None:
    endpoint.configure(AGENT_URL)
    with respx.mock:
        route = respx.get(f"{AGENT_URL}/health")
        if isinstance(reply, Exception):
            route.mock(side_effect=reply)
        else:
            route.mock(return_value=reply)
        result = await endpoint.AgentProbe().check()

    assert endpoint.AgentProbe.name == "agent"
    assert result == check


async def test_agent_probe_times_out_inside_the_probe_budget() -> None:
    """The client gives up before `_guarded` does, so its own error is reported."""
    endpoint.configure(AGENT_URL)
    seen: list[dict[str, float | None]] = []

    def stall(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions["timeout"])
        raise httpx.ReadTimeout("stalled", request=request)

    with respx.mock:
        respx.get(f"{AGENT_URL}/health").mock(side_effect=stall)
        await endpoint.AgentProbe().check()

    assert all(t < PROBE_TIMEOUT for t in seen[0].values() if t is not None)
