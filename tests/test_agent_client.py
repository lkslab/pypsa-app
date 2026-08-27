"""Agent service SSE client."""

import httpx
import pytest
import respx

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.services.agent_client import AgentServiceError, stream_turn

SSE_BODY = 'event: text-delta\ndata: {"delta": "Hi"}\n\nevent: done\ndata: {}\n\n'


@pytest.fixture(autouse=True)
def _agent_url(monkeypatch) -> None:
    # Server mode exercises the HTTP transport these tests mock with respx.
    monkeypatch.setattr(settings_module.settings, "mode", "server")
    monkeypatch.setattr(
        settings_module.settings, "agent_service_url", "http://agent:8000"
    )


@respx.mock
async def test_stream_turn_parses_events() -> None:
    respx.post("http://agent:8000/turns").mock(
        return_value=httpx.Response(
            200, text=SSE_BODY, headers={"content-type": "text/event-stream"}
        )
    )
    events = [e async for e in stream_turn({"session_id": "s"})]
    assert [(e.event, e.data) for e in events] == [
        ("text-delta", {"delta": "Hi"}),
        ("done", {}),
    ]


@respx.mock
async def test_stream_turn_flushes_trailing_event_without_blank_line() -> None:
    body = 'event: text-delta\ndata: {"delta": "Hi"}\n\nevent: done\ndata: {}\n'
    respx.post("http://agent:8000/turns").mock(
        return_value=httpx.Response(
            200, text=body, headers={"content-type": "text/event-stream"}
        )
    )
    events = [e async for e in stream_turn({"session_id": "s"})]
    assert [(e.event, e.data) for e in events] == [
        ("text-delta", {"delta": "Hi"}),
        ("done", {}),
    ]


@respx.mock
async def test_unreachable_maps_to_503() -> None:
    respx.post("http://agent:8000/turns").mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(AgentServiceError) as err:
        _ = [e async for e in stream_turn({})]
    assert err.value.status_code == 503


@respx.mock
async def test_upstream_error_maps_to_502() -> None:
    respx.post("http://agent:8000/turns").mock(
        return_value=httpx.Response(500, text="boom")
    )
    with pytest.raises(AgentServiceError) as err:
        _ = [e async for e in stream_turn({})]
    assert err.value.status_code == 502
