"""`stream_nodes` tags child events and the turn stream owns its run's tasks."""

import asyncio
from collections.abc import AsyncIterator

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from pypsa_app.backend.agent import tools  # noqa: F401 registers the tool effects
from pypsa_app.backend.agent.effects import touched
from pypsa_app.backend.agent.events import (
    Tag,
    TreeBudget,
    TreeBudgetExceeded,
    TurnEvent,
    stream_nodes,
)
from pypsa_app.backend.schemas.agent import ToolCallPart
from pypsa_app.backend.schemas.turn_events import TextDeltaEvent, ToolResultEvent
from pypsa_app.backend.services.agent.turn_sink import NewPart, ToolReturn


def _model(tool: str = "write_artifact") -> FunctionModel:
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
    child: Agent[None, str] = Agent(_model())

    @child.tool_plain
    def write_artifact(x: int) -> str:
        return "pong"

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
    assert (calls[0].id, calls[0].name, calls[0].args) == (
        "c1",
        "write_artifact",
        {"x": 1},
    )
    assert (calls[0].agent, calls[0].parent_id) == (None, None)
    results = [e for e in events if isinstance(e, ToolResultEvent)]
    assert len(results) == 1
    assert results[0].touched == touched("write_artifact")
    assert events.index(NewPart(calls[0])) < events.index(results[0])
    # The whole return rides beside the preview, for the stored part only.
    assert ToolReturn(id="c1", result="pong") in events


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
    async def write_artifact(x: int) -> str:
        started.set()
        try:
            await blocker.wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise
        return "pong"

    monkeypatch.setattr(loop, "agent", child)
    monkeypatch.setattr(loop, "build_model", lambda cfg: _model())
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
    for tool in ("save_report", "edit_report"):
        ref = ref_part(tool, {"report_id": str(report_id), "name": "R", "x": 1})
        assert ref == NewPart(
            ReportRefPart(type="report-ref", report_id=report_id, name="R")
        )
        assert ref_part(tool, {"error": "conflict", "status": 409}) is None
        assert ref_part(tool, {"error": "invalid", "status": 422}) is None


def test_ref_parts_draw_one_card_per_shown_plot() -> None:
    from uuid import uuid4

    from pypsa_app.backend.agent.events import ref_parts
    from pypsa_app.backend.schemas.agent import ChartRefPart

    project_id, one, two = uuid4(), uuid4(), uuid4()
    content = {
        "project_id": str(project_id),
        "entries": [
            {
                "entry_id": str(one),
                "scope_kind": "network",
                "scope_id": "networks/a.record",
                "slug": "02-annual-energy-flows",
                "title": "Annual energy flows — a",
                "gist": "Where the energy goes.",
            },
            {
                "entry_id": str(two),
                "scope_kind": "network",
                "scope_id": "networks/a.record",
                "slug": None,
                "title": "System cost treemap — a",
                "gist": "Where the cost goes.",
            },
        ],
    }
    parts = ref_parts("show_plots", content)
    assert [p.part for p in parts] == [
        ChartRefPart(
            type="chart-ref",
            project_id=project_id,
            scope_kind="network",
            scope_id="networks/a.record",
            entry_id=one,
            title="Annual energy flows — a",
            gist="Where the energy goes.",
        ),
        ChartRefPart(
            type="chart-ref",
            project_id=project_id,
            scope_kind="network",
            scope_id="networks/a.record",
            entry_id=two,
            title="System cost treemap — a",
            gist="Where the cost goes.",
        ),
    ]
    assert (
        ref_parts("show_plots", {"error": "No plot 'x' in this project's ledger"}) == []
    )
    assert ref_parts("edit_report", {"error": "conflict"}) == []
