"""The generated dispatcher tool, one per registered subagent config, mounted
on the consultant agent's `dispatch_toolset`.

Uses the loop-test seam from `tests/test_agent_service_loop.py`. A scripted
`FunctionModel` drives `turn_events`, and respx mocks the dispatch back
channel.
"""

import json

import httpx
import respx
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from agent.loop import turn_events
from agent.schemas import AppConfig, ModelConfig, TurnRequest
from tests.helpers.subagents import fixture_config, registered_fixture

__all__ = ["registered_fixture"]

DISPATCH_URL = "http://app:8000/api/v1/agent/subagents"


def _request(prompt: str = "ask the scout") -> TurnRequest:
    return TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt=prompt,
        active_skill="study",
        model=ModelConfig(
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com/v1/",
        ),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
    )


@respx.mock
async def test_fixture_scout_tool_has_exact_params_and_description(
    registered_fixture,
) -> None:
    received_info: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        received_info.append(info)
        yield "no tools needed"

    from agent.tools import agent

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_request())]

    assert received_info
    tool = next(t for t in received_info[0].function_tools if t.name == "fixture_scout")
    assert tool.description == registered_fixture.description
    assert set(tool.parameters_json_schema["properties"]) == {"question", "detail"}


@respx.mock
async def test_gate_false_hides_the_tool() -> None:
    from agent.subagents import register, unregister

    config = fixture_config(name="fixture_scout", gate=lambda deps: False)
    register(config)
    try:
        received_info: list[AgentInfo] = []

        async def stream_model(messages, info: AgentInfo):
            received_info.append(info)
            yield "no tools needed"

        from agent.tools import agent

        with agent.override(model=FunctionModel(stream_function=stream_model)):
            [e async for e in turn_events(_request())]

        assert received_info
        names = {t.name for t in received_info[0].function_tools}
        assert "fixture_scout" not in names
    finally:
        unregister(config.name)


@respx.mock
async def test_dispatch_posts_input_and_call_id_then_halts(registered_fixture) -> None:
    route = respx.post(DISPATCH_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "monitor_id": "mon-1",
                "session_id": "s1",
                "name": "fixture_scout",
                "status": "pending",
            },
        )
    )
    received_info: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        received_info.append(info)
        if len(messages) == 1:
            args = json.dumps({"question": "What is peak load?", "detail": "in 2030"})
            yield {0: DeltaToolCall(name="fixture_scout", json_args=args)}
        else:
            yield "Dispatched, I'll let you know."

    from agent.tools import agent

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(_request())]

    assert route.called
    body = json.loads(route.calls[0].request.content)
    assert body["name"] == "fixture_scout"
    assert body["input"] == {"question": "What is peak load?", "detail": "in 2030"}
    assert body["call_id"] is not None

    # exactly one more request with no tools (halt)
    assert len(received_info) == 2
    assert received_info[1].function_tools == []

    history = next(d for n, d in events if n == "history")
    tool_return = next(
        part
        for message in history["messages"]
        for part in message["parts"]
        if part["part_kind"] == "tool-return"
    )
    assert tool_return["content"] == {
        "monitor_id": "mon-1",
        "session_id": "s1",
        "name": "fixture_scout",
        "status": "pending",
    }
    names = [n for n, _ in events]
    assert names.count("tool-call") == 1
    assert "done" in names


@respx.mock
async def test_dispatch_conflict_returns_error_without_halting(
    registered_fixture,
) -> None:
    respx.post(DISPATCH_URL).mock(
        return_value=httpx.Response(409, json={"detail": "already dispatched"})
    )
    received_info: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        received_info.append(info)
        if len(messages) == 1:
            args = json.dumps({"question": "What is peak load?"})
            yield {0: DeltaToolCall(name="fixture_scout", json_args=args)}
        else:
            yield "Could not dispatch."

    from agent.tools import agent

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        events = [e async for e in turn_events(_request())]

    history = next(d for n, d in events if n == "history")
    tool_return = next(
        part
        for message in history["messages"]
        for part in message["parts"]
        if part["part_kind"] == "tool-return"
    )
    assert tool_return["content"] == {"error": "already dispatched"}
    # No halt, the model's next request still carries tools.
    assert len(received_info) == 2
    assert any(t.name == "fixture_scout" for t in received_info[1].function_tools)


async def test_nothing_registered_leaves_consultant_tools_unchanged() -> None:
    from agent.subagents import get_config

    received_info: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        received_info.append(info)
        yield "ok"

    from agent.tools import agent

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_request())]

    assert received_info
    names = {t.name for t in received_info[0].function_tools}
    assert "fixture_scout" not in names
    assert get_config("fixture_scout") is None
