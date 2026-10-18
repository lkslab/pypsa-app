"""`stream_nodes` tags child events and the turn stream owns its run's tasks."""

import asyncio
from collections.abc import AsyncIterator

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from pypsa_app.backend.agent.events import TreeBudget, TreeBudgetExceeded, stream_nodes


def _model() -> FunctionModel:
    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        if len(messages) == 1:
            yield "thinking"
            yield {
                0: DeltaToolCall(name="ping", json_args='{"x": 1}', tool_call_id="c1")
            }
        else:
            yield "done"

    return FunctionModel(stream_function=stream)


def _agent() -> Agent[None, str]:
    child: Agent[None, str] = Agent(_model())

    @child.tool_plain
    def ping(x: int) -> str:
        return "pong"

    return child


async def _events(tag: dict[str, str] | None) -> list[tuple[str, dict]]:
    async with _agent().iter("hi") as run:
        return [e async for e in stream_nodes(run, budget=TreeBudget(10), tag=tag)]


async def test_untagged_stream_carries_text_and_tool_events() -> None:
    names = [n for n, _ in await _events(None)]
    assert "text-delta" in names
    assert names.count("tool-call") == 1
    assert names.count("tool-result") == 1


async def test_tagged_stream_drops_text_and_tags_tool_events() -> None:
    events = await _events({"subagent": "s1"})
    assert all(n != "text-delta" for n, _ in events)
    calls = [d for n, d in events if n in ("tool-call", "tool-result")]
    assert len(calls) == 2
    assert all(d["subagent"] == "s1" for d in calls)
    assert calls[0]["id"] == "c1"


async def test_budget_spends_per_model_request() -> None:
    async with _agent().iter("hi") as run:
        with pytest.raises(TreeBudgetExceeded, match="Request budget of 1"):
            async for _ in stream_nodes(run, budget=TreeBudget(1)):
                pass


async def test_closing_the_turn_stream_cancels_a_running_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_contract.schemas import AppConfig, ModelConfig, TurnRequest
    from pypsa_app.backend.agent import loop

    started = asyncio.Event()
    cancelled: list[bool] = []
    blocker = asyncio.Event()

    child: Agent[None, str] = Agent(_model())

    @child.tool_plain
    async def ping(x: int) -> str:
        started.set()
        try:
            await blocker.wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise
        return "pong"

    monkeypatch.setattr(loop, "agent", child)
    monkeypatch.setattr(loop, "build_model", lambda cfg: _model())
    request = TurnRequest(
        session_id="s",
        message_id="m",
        user_id="u",
        prompt="hi",
        history=[],
        roles={"chat": ModelConfig(model="x", api_key="k", base_url="http://x/")},
        app=AppConfig(base_url="http://app:8000", turn_token="t"),
    )
    stream = loop.turn_events(request)
    async for event, _ in stream:
        if event == "tool-call":
            break
    await asyncio.wait_for(started.wait(), 5)
    await stream.aclose()
    assert cancelled == [True]
