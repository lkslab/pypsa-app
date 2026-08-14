"""The loop translates a PydanticAI run into the SSE event protocol."""

import json

import httpx
import pytest
import respx
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.models.test import TestModel

from agent.loop import turn_events
from agent.schemas import AppConfig, ChatMessage, ModelConfig, TurnRequest
from agent.tools import agent


def _request() -> TurnRequest:
    return TurnRequest(
        session_id="s1",
        messages=[ChatMessage(role="user", content="list my networks")],
        model=ModelConfig(provider="anthropic", model="claude-sonnet-4-5", api_key="k"),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
    )


def _parse(events: list[str]) -> list[tuple[str, dict]]:
    parsed = []
    for chunk in events:
        lines = chunk.strip().splitlines()
        name = lines[0].removeprefix("event: ")
        data = json.loads(lines[1].removeprefix("data: "))
        parsed.append((name, data))
    return parsed


@respx.mock
async def test_plain_text_turn() -> None:
    with agent.override(
        model=TestModel(call_tools=[], custom_output_text="Hello there")
    ):
        events = _parse([e async for e in turn_events(_request())])
    names = [n for n, _ in events]
    assert names[-1] == "done"
    text_deltas = [d for n, d in events if n == "text-delta"]
    assert len(text_deltas) > 1
    text = "".join(d.get("delta", "") for d in text_deltas)
    assert text == "Hello there"
    assert any(n == "usage" for n, _ in events)


@respx.mock
async def test_tool_call_turn_emits_tool_events() -> None:
    respx.get("http://app:8000/api/v1/agent/networks").mock(
        return_value=httpx.Response(200, json=[{"id": "n1", "name": "scenario-a"}])
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="list_networks", json_args="{}")}
        else:
            yield "You have one network."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = _parse([e async for e in turn_events(_request())])

    names = [n for n, _ in events]
    assert "tool-call" in names
    assert "tool-result" in names
    tool_call = next(d for n, d in events if n == "tool-call")
    assert tool_call["name"] == "list_networks"


@respx.mock
async def test_save_report_emits_report_created() -> None:
    respx.post("http://app:8000/api/v1/agent/reports").mock(
        return_value=httpx.Response(
            201,
            json={"report_id": "8a3a2e6e-0000-0000-0000-000000000000", "name": "R"},
        )
    )

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"name": "R", "markdown": "## A\nx"})
            yield {0: DeltaToolCall(name="save_report", json_args=args)}
        else:
            yield "Saved."

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = _parse([e async for e in turn_events(_request())])

    created = next(d for n, d in events if n == "report-created")
    assert created["name"] == "R"


async def test_provider_error_becomes_error_event() -> None:
    async def stream_boom(messages, info: AgentInfo):
        msg = "rate limited"
        raise RuntimeError(msg)
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    with agent.override(model=FunctionModel(stream_function=stream_boom)):
        events = _parse([e async for e in turn_events(_request())])
    assert events[-1][0] == "done"
    assert any(n == "error" for n, _ in events)


async def test_missing_api_key_becomes_error_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    request = TurnRequest(
        session_id="s1",
        messages=[ChatMessage(role="user", content="hi")],
        model=ModelConfig(
            provider="anthropic", model="claude-sonnet-4-5", api_key=None
        ),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
    )
    events = _parse([e async for e in turn_events(request)])
    assert events[-1][0] == "done"
    assert any(n == "error" for n, _ in events)
