"""`stream_nodes` tags child events and the turn stream owns its run's tasks."""

import asyncio
from collections.abc import AsyncIterator

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.effects import Effects
from pypsa_app.backend.agent.events import (
    Tag,
    TreeBudget,
    TreeBudgetExceeded,
    TurnEvent,
    stream_nodes,
)
from pypsa_app.backend.schemas.agent import ToolCallPart
from pypsa_app.backend.schemas.turn_events import TextDeltaEvent, ToolResultEvent
from pypsa_app.backend.services.agent.turn_sink import NewPart
from tests.helpers.agent_llm import patch_build_model


def _model(tool: str = "write_file") -> FunctionModel:
    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        if len(messages) == 1:
            yield "thinking"
            yield {0: DeltaToolCall(name=tool, json_args='{"x": 1}', tool_call_id="c1")}
        else:
            yield "done"

    return FunctionModel(stream_function=stream)


def _agent() -> Agent[None, str]:
    toolset: FunctionToolset[None] = FunctionToolset(id="t")

    @effects.tool(toolset, touches=frozenset({"workdir"}))
    def write_file(x: int) -> str:
        return "pong"

    child: Agent[None, str] = Agent(_model(), toolsets=[toolset])

    return child


async def _events(tag: Tag | None) -> list[TurnEvent]:
    async with _agent().iter("hi") as run:
        return [e async for e in stream_nodes(run, budget=TreeBudget(10), tag=tag)]


async def test_untagged_stream_carries_text_and_tool_events() -> None:
    events = await _events(None)
    assert any(isinstance(e, TextDeltaEvent) for e in events)
    calls = [e.part for e in events if isinstance(e, NewPart)]
    assert len(calls) == 1
    assert isinstance(calls[0], ToolCallPart)
    assert (calls[0].id, calls[0].name, calls[0].args) == ("c1", "write_file", {"x": 1})
    assert (calls[0].agent, calls[0].parent_id) == (None, None)
    results = [e for e in events if isinstance(e, ToolResultEvent)]
    assert len(results) == 1
    assert results[0].touched == ["workdir"]
    assert events.index(NewPart(calls[0])) < events.index(results[0])


async def test_an_unknown_tool_yields_a_result_with_no_effects() -> None:
    agent: Agent[None, str] = Agent(_model("nope"))

    async with agent.iter("hi") as run:
        events = [e async for e in stream_nodes(run, budget=TreeBudget(10), tag=None)]

    results = [e for e in events if isinstance(e, ToolResultEvent)]
    assert len(results) == 1
    assert results[0].touched == []


async def test_tagged_stream_drops_text_and_tags_tool_call_parts() -> None:
    events = await _events(Tag(agent="s1", parent_id="p1"))
    assert not any(isinstance(e, TextDeltaEvent) for e in events)
    calls = [e.part for e in events if isinstance(e, NewPart)]
    assert len(calls) == 1
    assert isinstance(calls[0], ToolCallPart)
    assert (calls[0].agent, calls[0].parent_id) == ("s1", "p1")
    assert sum(isinstance(e, ToolResultEvent) for e in events) == 1


async def test_budget_spends_per_model_request() -> None:
    async with _agent().iter("hi") as run:
        with pytest.raises(TreeBudgetExceeded, match="Request budget of 1"):
            async for _ in stream_nodes(run, budget=TreeBudget(1)):
                pass


async def test_closing_the_turn_stream_cancels_a_running_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pypsa_app.backend.agent import loop
    from pypsa_app.backend.schemas.turn import ModelConfig
    from tests.helpers.agent import bare_deps, make_turn

    started = asyncio.Event()
    cancelled: list[bool] = []
    blocker = asyncio.Event()

    child: Agent[None, str] = Agent(_model())

    @child.tool_plain
    async def write_file(x: int) -> str:
        started.set()
        try:
            await blocker.wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise
        return "pong"

    monkeypatch.setattr(loop, "agent", child)
    patch_build_model(monkeypatch, _model())
    request = make_turn(
        roles={"chat": ModelConfig(model="x", api_key="k", base_url="http://x/")}
    )
    stream = loop.turn_events(request, bare_deps())
    async for event in stream:
        if isinstance(event, NewPart):
            break
    await asyncio.wait_for(started.wait(), 5)
    await stream.aclose()
    assert cancelled == [True]


def test_ref_part_for_reports_and_refusals() -> None:
    from uuid import uuid4

    from pypsa_app.backend.agent.events import ref_part
    from pypsa_app.backend.schemas.agent import ReportRefPart

    report_id = uuid4()
    chip = Effects((), ReportRefPart)
    ref = ref_part(chip, {"report_id": str(report_id), "name": "R", "x": 1})
    assert ref == NewPart(
        ReportRefPart(type="report-ref", report_id=report_id, name="R")
    )
    assert ref_part(chip, {"error": "conflict", "status": 409}) is None
    assert ref_part(chip, {"error": "invalid", "status": 422}) is None
    assert ref_part(None, {"report_id": str(report_id), "name": "R"}) is None
