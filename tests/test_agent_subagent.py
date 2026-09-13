"""Nested agent runs: tagged event forwarding, failure paths, and the loop's merge.

A throwaway nested agent with one tool runs under `FunctionModel` against a
`TurnDeps` whose event queue is a real `asyncio.Queue`, so the tests read
back exactly what the outer loop would stream. `_merge` is exercised on its
own with hand-built async generators.
"""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx
import pytest
from pydantic import BaseModel
from pydantic_ai import Agent, RunContext
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RunUsage

from agent.deps import TurnDeps
from agent.events import TurnEvent
from agent.loop import _merge
from agent.subagent import run_nested


class Outcome(BaseModel):
    answer: str


class Failure(BaseModel):
    error: str


@dataclass
class NestedDeps:
    turn: TurnDeps
    salt: str


nested_agent: Agent[NestedDeps, Outcome | Failure] = Agent(
    deps_type=NestedDeps,
    output_type=(Outcome, Failure),
    instructions="Look then answer.",
)


@nested_agent.tool
async def look(ctx: RunContext[NestedDeps], where: str) -> str:
    """Look somewhere."""
    return f"{where}:{ctx.deps.salt}"


@pytest.fixture
async def deps():
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            events=asyncio.Queue(),
        )


def _final(info: AgentInfo, kind: str, data: dict) -> ModelResponse:
    tool_name = next(t.name for t in info.output_tools if t.name.endswith(kind))
    return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=data)])


def _look_then_answer(messages: list, info: AgentInfo) -> ModelResponse:
    if len(messages) == 1:
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="look", args={"where": "here"}, tool_call_id="c1"
                )
            ]
        )
    return _final(info, "Outcome", {"answer": "found"})


async def _run(deps: TurnDeps, usage: RunUsage | None = None) -> Outcome | Failure:
    return await run_nested(
        nested_agent,
        "look around",
        deps=deps,
        nested_deps=NestedDeps(turn=deps, salt="s"),
        usage=usage or RunUsage(),
        name="looker",
        parent_id="outer-1",
        on_failure=lambda m: Failure(error=m),
    )


def _drain(queue: asyncio.Queue[TurnEvent]) -> list[TurnEvent]:
    events: list[TurnEvent] = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


async def test_nested_tool_calls_are_forwarded_tagged_with_agent_and_parent(
    deps: TurnDeps,
) -> None:
    with nested_agent.override(model=FunctionModel(_look_then_answer)):
        outcome = await _run(deps)

    assert outcome == Outcome(answer="found")
    assert deps.events is not None
    events = _drain(deps.events)
    assert [name for name, _ in events] == ["tool-call", "tool-result"]
    call, result = events[0][1], events[1][1]
    assert call == {
        "id": "c1",
        "name": "look",
        "args": {"where": "here"},
        "agent": "looker",
        "parent_id": "outer-1",
    }
    assert result["id"] == "c1"
    assert result["name"] == "look"
    assert result["summary"] == "here:s"
    assert result["result"] == "here:s"
    assert result["agent"] == "looker"
    assert result["parent_id"] == "outer-1"


async def test_output_tool_calls_are_not_forwarded(deps: TurnDeps) -> None:
    """The final_result call is the output, not a tool the observer should see."""

    def answer_at_once(messages: list, info: AgentInfo) -> ModelResponse:
        return _final(info, "Outcome", {"answer": "now"})

    with nested_agent.override(model=FunctionModel(answer_at_once)):
        outcome = await _run(deps)

    assert outcome == Outcome(answer="now")
    assert deps.events is not None
    assert _drain(deps.events) == []


async def test_runs_without_a_listening_queue() -> None:
    async with httpx.AsyncClient() as http:
        quiet = TurnDeps(app_base_url="http://app:8000", turn_token="tok", http=http)
        with nested_agent.override(model=FunctionModel(_look_then_answer)):
            outcome = await _run(quiet)

    assert outcome == Outcome(answer="found")


async def test_shares_the_outer_usage_counter(deps: TurnDeps) -> None:
    usage = RunUsage()
    with nested_agent.override(model=FunctionModel(_look_then_answer)):
        await _run(deps, usage)

    assert usage.requests == 2  # the look call and the answer


async def test_a_model_that_never_answers_hits_the_cap_and_fails(
    deps: TurnDeps,
) -> None:
    def look_forever(messages: list, info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[ToolCallPart(tool_name="look", args={"where": "again"})]
        )

    with nested_agent.override(model=FunctionModel(look_forever)):
        outcome = await run_nested(
            nested_agent,
            "look around",
            deps=deps,
            nested_deps=NestedDeps(turn=deps, salt="s"),
            usage=RunUsage(),
            name="looker",
            parent_id=None,
            on_failure=lambda m: Failure(error=m),
            request_limit=3,
        )

    assert isinstance(outcome, Failure)
    assert "request_limit" in outcome.error


async def test_the_cap_is_the_nested_runs_own_budget(deps: TurnDeps) -> None:
    """Requests the turn already spent neither eat the cap nor get lost."""
    usage = RunUsage(requests=40)
    with nested_agent.override(model=FunctionModel(_look_then_answer)):
        outcome = await run_nested(
            nested_agent,
            "look around",
            deps=deps,
            nested_deps=NestedDeps(turn=deps, salt="s"),
            usage=usage,
            name="looker",
            parent_id=None,
            on_failure=lambda m: Failure(error=m),
            request_limit=2,
        )

    assert outcome == Outcome(answer="found")
    assert usage.requests == 42


async def test_a_failed_run_still_bills_the_turn(deps: TurnDeps) -> None:
    def look_forever(messages: list, info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[ToolCallPart(tool_name="look", args={"where": "again"})]
        )

    usage = RunUsage()
    with nested_agent.override(model=FunctionModel(look_forever)):
        outcome = await run_nested(
            nested_agent,
            "look around",
            deps=deps,
            nested_deps=NestedDeps(turn=deps, salt="s"),
            usage=usage,
            name="looker",
            parent_id=None,
            on_failure=lambda m: Failure(error=m),
            request_limit=3,
        )

    assert isinstance(outcome, Failure)
    assert "looker ran out of its 3-request budget" in outcome.error
    assert usage.requests == 3


async def test_concurrent_nested_runs_do_not_eat_each_others_budget(
    deps: TurnDeps,
) -> None:
    """Two dispatches in one response run in parallel on one turn counter.

    Each needs three requests (look, look, answer) under a cap of three; with
    the cap set relative to the shared counter, the second run would have
    been cut off by the first one's requests.
    """

    def look_twice_then_answer(messages: list, info: AgentInfo) -> ModelResponse:
        if len(messages) < 4:  # prompt, call, result, call, result
            return ModelResponse(
                parts=[ToolCallPart(tool_name="look", args={"where": "here"})]
            )
        return _final(info, "Outcome", {"answer": "found"})

    usage = RunUsage()

    async def one() -> Outcome | Failure:
        return await run_nested(
            nested_agent,
            "look around",
            deps=deps,
            nested_deps=NestedDeps(turn=deps, salt="s"),
            usage=usage,
            name="looker",
            parent_id=None,
            on_failure=lambda m: Failure(error=m),
            request_limit=3,
        )

    with nested_agent.override(model=FunctionModel(look_twice_then_answer)):
        first, second = await asyncio.gather(one(), one())

    assert first == Outcome(answer="found")
    assert second == Outcome(answer="found")
    assert usage.requests == 6


async def test_plain_text_instead_of_an_output_becomes_a_failure(
    deps: TurnDeps,
) -> None:
    def chatter(messages: list, info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(content="just talking")])

    with nested_agent.override(model=FunctionModel(chatter)):
        outcome = await run_nested(
            nested_agent,
            "look around",
            deps=deps,
            nested_deps=NestedDeps(turn=deps, salt="s"),
            usage=RunUsage(),
            name="looker",
            parent_id=None,
            on_failure=lambda m: Failure(error=m),
            request_limit=2,
        )

    assert isinstance(outcome, Failure)
    assert outcome.error


# --- _merge --------------------------------------------------------------------


async def _items(*values: str) -> AsyncIterator[str]:
    for value in values:
        yield value


async def test_merge_with_an_idle_queue_yields_the_stream_and_ends() -> None:
    queue: asyncio.Queue[TurnEvent] = asyncio.Queue()

    merged = [item async for item in _merge(_items("a", "b", "c"), queue)]

    assert merged == ["a", "b", "c"]


async def test_merge_drains_queue_items_before_the_stream_item_that_produced_them() -> (
    None
):
    """What a tool pushed while running comes out before the tool's own result."""
    queue: asyncio.Queue[TurnEvent] = asyncio.Queue()

    async def stream() -> AsyncIterator[str]:
        yield "call"
        await queue.put(("tool-call", {"id": "n1"}))
        await queue.put(("tool-result", {"id": "n1"}))
        yield "result"

    merged = [item async for item in _merge(stream(), queue)]

    assert merged == [
        "call",
        ("tool-call", {"id": "n1"}),
        ("tool-result", {"id": "n1"}),
        "result",
    ]


async def test_merge_lets_queue_items_out_while_the_stream_is_silent() -> None:
    queue: asyncio.Queue[TurnEvent] = asyncio.Queue()
    release = asyncio.Event()
    saw_call = asyncio.Event()
    saw_live = asyncio.Event()
    seen: list[object] = []

    async def stream() -> AsyncIterator[str]:
        yield "call"
        await release.wait()
        yield "result"

    async def consume() -> None:
        async for item in _merge(stream(), queue):
            seen.append(item)
            if item == "call":
                saw_call.set()
            elif isinstance(item, tuple):
                saw_live.set()

    task = asyncio.create_task(consume())
    await saw_call.wait()
    await queue.put(("tool-call", {"id": "live"}))
    await saw_live.wait()
    assert seen == ["call", ("tool-call", {"id": "live"})]
    release.set()
    await task
    assert seen == ["call", ("tool-call", {"id": "live"}), "result"]


async def test_merge_propagates_a_stream_error() -> None:
    queue: asyncio.Queue[TurnEvent] = asyncio.Queue()

    async def broken() -> AsyncIterator[str]:
        yield "one"
        msg = "boom"
        raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="boom"):
        _ = [item async for item in _merge(broken(), queue)]
