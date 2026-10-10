"""Agent service SSE client."""

import asyncio
import json

import httpx
import pytest
import respx
from pydantic_ai.models.test import TestModel

import pypsa_app.backend.settings as settings_module
from agent.tools import agent
from agent_contract.schemas import TurnRequest
from pypsa_app.backend.services.agent.client import (
    request_title,
    start_agent_turn,
    stream_turn,
)
from pypsa_app.backend.services.agent.errors import AgentServiceError

SSE_BODY = 'event: text-delta\ndata: {"delta": "Hi"}\n\nevent: done\ndata: {}\n\n'


def _turn_request(**overrides: object) -> TurnRequest:
    payload = {
        "session_id": "s",
        "message_id": "m",
        "user_id": "u1",
        "prompt": "hi",
        "roles": {"chat": {"model": "claude", "base_url": "http://llm"}},
        "app": {"base_url": "http://app", "turn_token": "t"},
        **overrides,
    }
    return TurnRequest.model_validate(payload)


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
    events = [e async for e in stream_turn(_turn_request())]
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
    events = [e async for e in stream_turn(_turn_request())]
    assert [(e.event, e.data) for e in events] == [
        ("text-delta", {"delta": "Hi"}),
        ("done", {}),
    ]


@respx.mock
async def test_stream_turn_posts_the_request_model_dump() -> None:
    """Server mode posts exactly `request.model_dump(mode="json")`, not some
    hand-rolled dict, so a field the model adds is never silently dropped."""
    route = respx.post("http://agent:8000/turns").mock(
        return_value=httpx.Response(
            200, text=SSE_BODY, headers={"content-type": "text/event-stream"}
        )
    )
    request = _turn_request()
    _ = [e async for e in stream_turn(request)]
    assert route.called
    assert json.loads(route.calls[0].request.content) == request.model_dump(mode="json")


@respx.mock
async def test_unreachable_maps_to_503() -> None:
    respx.post("http://agent:8000/turns").mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(AgentServiceError) as err:
        _ = [e async for e in stream_turn(_turn_request())]
    assert err.value.status_code == 503


@respx.mock
async def test_upstream_error_maps_to_502() -> None:
    respx.post("http://agent:8000/turns").mock(
        return_value=httpx.Response(500, text="boom")
    )
    with pytest.raises(AgentServiceError) as err:
        _ = [e async for e in stream_turn(_turn_request())]
    assert err.value.status_code == 502


def _title_payload() -> dict:
    return {
        "model": {"model": "test-model", "api_key": "k", "base_url": "http://unused"},
        "user_text": "How much storage do we need?",
        "assistant_text": "It depends on the resolution.",
    }


@respx.mock
async def test_start_agent_turn_posts_the_request_and_accepts_202() -> None:
    route = respx.post("http://agent:8000/turns").mock(
        return_value=httpx.Response(202, json={"accepted": True})
    )
    request = _turn_request()
    await start_agent_turn(request)
    assert json.loads(route.calls[0].request.content) == request.model_dump(mode="json")


@respx.mock
async def test_start_agent_turn_unreachable_maps_to_503() -> None:
    respx.post("http://agent:8000/turns").mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(AgentServiceError) as err:
        await start_agent_turn(_turn_request())
    assert err.value.status_code == 503


@respx.mock
async def test_start_agent_turn_timeout_maps_to_504() -> None:
    respx.post("http://agent:8000/turns").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(AgentServiceError) as err:
        await start_agent_turn(_turn_request())
    assert err.value.status_code == 504


@respx.mock
async def test_start_agent_turn_other_transport_errors_map_to_503() -> None:
    respx.post("http://agent:8000/turns").mock(side_effect=httpx.ReadError("reset"))
    with pytest.raises(AgentServiceError) as err:
        await start_agent_turn(_turn_request())
    assert err.value.status_code == 503


@pytest.mark.parametrize("status", [200, 500, 503], ids=["ok", "boom", "draining"])
@respx.mock
async def test_start_agent_turn_non_202_maps_to_502(status: int) -> None:
    respx.post("http://agent:8000/turns").mock(
        return_value=httpx.Response(status, text="nope")
    )
    with pytest.raises(AgentServiceError) as err:
        await start_agent_turn(_turn_request())
    assert err.value.status_code == 502


@respx.mock
@pytest.mark.usefixtures("agent_asgi")
async def test_start_agent_turn_runs_through_the_asgi_agent() -> None:
    """The real agent accepts the turn with 202 and the job pushes to the api."""
    pushed = asyncio.Event()

    def ack(request: httpx.Request) -> httpx.Response:
        batch = json.loads(request.content)
        if batch["final"]:
            pushed.set()
        top = batch["events"][-1]["seq"] if batch["events"] else 0
        return httpx.Response(200, json={"acked_seq": top, "cancel": False})

    route = respx.post("http://app/api/v1/agent/turns/m/push").mock(side_effect=ack)
    with agent.override(model=TestModel(call_tools=[], custom_output_text="Hi")):
        await start_agent_turn(_turn_request())
        await asyncio.wait_for(pushed.wait(), 10)

    assert route.calls.last.request.headers["authorization"] == "Bearer t"


@respx.mock
async def test_request_title_unreachable_maps_to_503() -> None:
    respx.post("http://agent:8000/titles").mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(AgentServiceError) as err:
        await request_title(_title_payload())
    assert err.value.status_code == 503


@respx.mock
async def test_request_title_upstream_error_maps_to_502() -> None:
    respx.post("http://agent:8000/titles").mock(
        return_value=httpx.Response(500, text="boom")
    )
    with pytest.raises(AgentServiceError) as err:
        await request_title(_title_payload())
    assert err.value.status_code == 502


@respx.mock
async def test_request_title_server_returns_title_field() -> None:
    respx.post("http://agent:8000/titles").mock(
        return_value=httpx.Response(200, json={"title": "Storage Needs"})
    )
    title = await request_title(_title_payload())
    assert title == "Storage Needs"
