"""Agent service SSE client."""

import asyncio
import json

import httpx
import pytest
import respx
from pydantic_ai.models.test import TestModel

import pypsa_app.backend.settings as settings_module
from agent_contract.schemas import TurnRequest
from pypsa_app.backend.agent.tools import agent
from pypsa_app.backend.services.agent.client import start_agent_turn
from pypsa_app.backend.services.agent.errors import AgentServiceError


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
