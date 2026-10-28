"""`run_subagent` runs a subagent in-process, seen through `turn_events`."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from pydantic_ai import RunContext
from pydantic_ai.messages import ModelMessage, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.context import load_tree
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.events import TurnEvent
from pypsa_app.backend.agent.loop import turn_deps, turn_events
from pypsa_app.backend.agent.subagents import (
    SALVAGE_PROMPT,
    Delegated,
    DelegationFailure,
    SubagentDeps,
    define,
    run_subagent,
)
from pypsa_app.backend.agent.tools import agent
from pypsa_app.backend.schemas.agent import ToolCallPart
from pypsa_app.backend.schemas.turn import ModelConfig
from pypsa_app.backend.schemas.turn_events import (
    DoneEvent,
    FailureEvent,
    ToolResultEvent,
    UsageEvent,
)
from pypsa_app.backend.services.agent.turn_input import TurnInput
from pypsa_app.backend.services.agent.turn_sink import DelegationEnd, History, NewPart
from runner.calls.executor import LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.calls.runtime import CallSurface
from runner.envstore import DisabledEnvs
from tests.helpers.agent import make_turn, of, tool_calls
from tests.helpers.agent_llm import patch_build_model

FIXTURES = Path(__file__).parent / "fixtures" / "context"


class HelperOutput(BaseModel):
    answer: str


class _Probe:
    """What the scripted child tool observes and how the models behave."""

    child = "answer"  # answer | loop | text | raise
    salvage = "answer"  # answer | text
    salvaged = 0  # requests the wind-down run made
    parent = "call_helper"
    inside = 0
    peak = 0
    entered = 0
    cancelled = False
    fan = 6
    ping = False  # the parent makes one more tool call after its first

    def __init__(self) -> None:
        self.gate = asyncio.Event()


PROBE = _Probe()


async def look(ctx: RunContext[SubagentDeps], where: str) -> str:
    PROBE.inside += 1
    PROBE.entered += 1
    PROBE.peak = max(PROBE.peak, PROBE.inside)
    try:
        if PROBE.parent == "call_helper_forever":
            await PROBE.gate.wait()
        await asyncio.sleep(0.02)
    except asyncio.CancelledError:
        PROBE.cancelled = True
        raise
    finally:
        PROBE.inside -= 1
    return f"saw {where}"


HELPER = define(
    load_tree(FIXTURES / "valid"),
    "helper",
    output_type=HelperOutput,
    toolsets=[FunctionToolset([look])],
)


async def call_helper(
    ctx: RunContext[TurnDeps], task: str
) -> HelperOutput | DelegationFailure:
    result = await run_subagent(HELPER, task, ctx)
    return result.output if isinstance(result, Delegated) else result


async def call_helpers(ctx: RunContext[TurnDeps], n: int) -> list[str]:
    results = await asyncio.gather(
        *(run_subagent(HELPER, str(i), ctx) for i in range(n))
    )
    return [
        r.status if isinstance(r, DelegationFailure) else r.output.answer
        for r in results
    ]


async def call_helper_forever(ctx: RunContext[TurnDeps]) -> str:
    result = await run_subagent(HELPER, "forever", ctx)
    return str(result)


async def ping(ctx: RunContext[TurnDeps]) -> str:
    return "pong"


PARENT_TOOLS = FunctionToolset([call_helper, call_helpers, call_helper_forever, ping])


def _returns(messages: list[ModelMessage]) -> int:
    return sum(isinstance(p, ToolReturnPart) for m in messages for p in m.parts)


def _winding_down(messages: list[ModelMessage]) -> bool:
    return any(
        isinstance(p, UserPromptPart) and p.content == SALVAGE_PROMPT
        for m in messages
        for p in m.parts
    )


async def _script(
    messages: list[ModelMessage], info: AgentInfo
) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
    names = {t.name for t in info.function_tools}
    returns = _returns(messages)
    if _winding_down(messages):
        PROBE.salvaged += 1
        if PROBE.salvage == "text":
            yield "I still would rather chat"
        else:
            yield {
                0: DeltaToolCall(name="final_result", json_args='{"answer": "partly"}')
            }
    elif "look" in names:
        if PROBE.child == "raise":
            msg = "child model exploded"
            raise RuntimeError(msg)
        if PROBE.child == "text":
            yield "I would rather chat"
        elif PROBE.child == "loop" or returns == 0:
            yield {0: DeltaToolCall(name="look", json_args='{"where": "here"}')}
        else:
            yield {
                0: DeltaToolCall(name="final_result", json_args='{"answer": "found"}')
            }
    elif returns == 0:
        args = {
            "call_helper": '{"task": "dig"}',
            "call_helpers": json.dumps({"n": PROBE.fan}),
            "call_helper_forever": "{}",
        }[PROBE.parent]
        yield {0: DeltaToolCall(name=PROBE.parent, json_args=args)}
    elif returns == 1 and PROBE.ping:
        yield {0: DeltaToolCall(name="ping", json_args="{}")}
    else:
        yield "all done"


@pytest.fixture(autouse=True)
def _declare_helper_effects(monkeypatch: pytest.MonkeyPatch) -> None:
    """Declare the plain-registered helper tools, restoring `TOUCHES` after."""
    for name in ("look", "call_helper", "call_helpers", "call_helper_forever", "ping"):
        monkeypatch.setitem(effects.TOUCHES, name, frozenset())


@pytest.fixture(autouse=True)
def _scripted_model(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_build_model(monkeypatch, FunctionModel(stream_function=_script))


@pytest.fixture(autouse=True)
def _reset() -> None:
    global PROBE
    PROBE = _Probe()


def _request(roles: dict[str, ModelConfig] | None = None) -> TurnInput:
    return make_turn(
        prompt="delegate please",
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5", api_key="k", base_url="http://x/"
            ),
            **(roles or {}),
        },
    )


def _events(turn: TurnInput) -> Any:
    deps = turn_deps(
        turn, CallSurface(LocalExecutor("pixi", WorkdirLocks()), DisabledEnvs())
    )
    return turn_events(turn, deps)


def _model() -> Any:
    return agent.override(toolsets=[PARENT_TOOLS])


async def _run(
    parent: str = "call_helper",
    child: str = "answer",
    roles: dict[str, ModelConfig] | None = None,
) -> list[TurnEvent]:
    PROBE.parent = parent
    PROBE.child = child
    with _model():
        return [e async for e in _events(_request(roles))]


def _named[T](events: list[TurnEvent], kind: type[T]) -> list[T]:
    return of(events, kind)


def _calls(events: list[TurnEvent]) -> list[ToolCallPart]:
    return tool_calls(events)


def _call(events: list[TurnEvent], name: str) -> ToolCallPart:
    return next(c for c in _calls(events) if c.name == name)


def _result(events: list[TurnEvent], name: str) -> ToolResultEvent:
    """The result of the first call to the tool `name`, matched by call id."""
    call_id = _call(events, name).id
    return next(r for r in of(events, ToolResultEvent) if r.id == call_id)


async def test_child_tool_events_are_tagged_and_precede_the_parent_result() -> None:
    events = await _run()

    call = _call(events, "call_helper")
    child = [c for c in _calls(events) if c.agent == "helper"]
    assert [c.name for c in child] == ["look"]
    assert all(c.parent_id == call.id for c in child)
    assert all(c.agent is None for c in _calls(events) if c.name == "call_helper")
    child_result = _result(events, "look")
    parent_result = _result(events, "call_helper")
    assert (
        events.index(NewPart(child[0]))
        < events.index(child_result)
        < events.index(parent_result)
    )
    assert "final_result" not in {c.name for c in _calls(events)}


async def test_result_summary_carries_the_typed_output() -> None:
    events = await _run()

    assert "found" in _result(events, "call_helper").summary
    (end,) = _named(events, DelegationEnd)
    assert end.status == "succeeded"
    assert end.output == {"answer": "found"}
    assert end.error is None
    assert end.requests == 2


async def test_one_delegation_end_with_typed_fields_and_no_start() -> None:
    events = await _run()

    (end,) = _named(events, DelegationEnd)
    call = _call(events, "call_helper")
    assert end.agent == "helper"
    assert end.parent_call_id == call.id
    assert end.input == {"brief": "dig"}
    assert end.call_id
    assert isinstance(end.started_at, datetime)
    # The child's tool call precedes the end, which precedes the parent's result.
    assert events.index(NewPart(_call(events, "look"))) < events.index(end)
    assert events.index(end) < events.index(_result(events, "call_helper"))


async def test_request_limit_exhaustion_salvages_a_partial_output() -> None:
    events = await _run(child="loop")

    (end,) = _named(events, DelegationEnd)
    assert end.status == "succeeded"
    assert end.output == {"answer": "partly"}
    assert end.error is None
    assert end.requests == 11
    assert PROBE.salvaged == 1
    assert "partly" in _result(events, "call_helper").summary
    (usage,) = _named(events, UsageEvent)
    assert usage.input_tokens >= end.input_tokens > 0
    assert not _named(events, DoneEvent)


async def test_a_salvage_without_output_fails_the_delegation() -> None:
    PROBE.salvage = "text"

    events = await _run(child="loop")

    (end,) = _named(events, DelegationEnd)
    assert end.status == "failed"
    assert end.output is None
    assert end.error
    assert end.requests > 10
    assert "failed" in _result(events, "call_helper").summary
    assert not _named(events, DoneEvent)


async def test_tree_budget_fails_the_child_and_the_turn_still_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("pypsa_app.backend.agent.deps.TREE_REQUEST_BUDGET", 5)

    events = await _run(child="loop")

    (end,) = _named(events, DelegationEnd)
    assert end.status == "failed"
    assert end.error is not None
    assert "Request budget of 5" in end.error
    assert PROBE.salvaged == 0
    assert _named(events, UsageEvent)


async def test_fan_out_never_runs_more_than_four_children_at_once() -> None:
    events = await _run(parent="call_helpers")

    assert PROBE.peak == 4
    assert PROBE.entered == 6
    ends = _named(events, DelegationEnd)
    assert len(ends) == 6
    assert {e.status for e in ends} == {"succeeded"}
    assert len({e.call_id for e in ends}) == 6


async def test_plain_text_child_is_a_failure() -> None:
    events = await _run(child="text")

    (end,) = _named(events, DelegationEnd)
    assert end.status == "failed"
    assert end.error
    assert not _named(events, DoneEvent)


async def test_raising_child_model_is_a_failure_with_its_message() -> None:
    events = await _run(child="raise")

    (end,) = _named(events, DelegationEnd)
    assert end.status == "failed"
    assert end.error is not None
    assert "child model exploded" in end.error
    assert "child model exploded" in _result(events, "call_helper").summary


async def test_closing_the_stream_cancels_the_childs_tool() -> None:
    PROBE.parent = "call_helper_forever"
    with _model():
        stream = _events(_request())
        async for event in stream:
            if (
                isinstance(event, NewPart)
                and isinstance(event.part, ToolCallPart)
                and event.part.name == "look"
            ):
                break
        await stream.aclose()
    await asyncio.sleep(0)

    assert PROBE.cancelled
    assert PROBE.inside == 0


async def test_history_holds_the_delegating_call_and_not_the_childs_transcript() -> (
    None
):
    events = await _run()

    (history,) = _named(events, History)
    tool_names = {
        part["tool_name"]
        for message in history.messages
        for part in message["parts"]
        if part["part_kind"] in {"tool-call", "tool-return"}
    }
    assert "call_helper" in tool_names
    assert "look" not in tool_names
    assert "final_result" not in tool_names
    assert "found" in json.dumps(history.messages)


async def test_children_past_the_default_request_limit_do_not_trip_the_parent() -> None:
    # 60 child requests: past pydantic-ai's default 50, under the tree's 80
    PROBE.fan = 30

    events = await _run(parent="call_helpers")

    ends = _named(events, DelegationEnd)
    assert len(ends) == 30
    assert {e.status for e in ends} == {"succeeded"}
    assert sum(e.requests for e in ends) > 50
    assert not _named(events, FailureEvent)


async def test_child_tool_calls_do_not_count_against_the_parents_tool_budget() -> None:
    PROBE.fan = 30  # 30 child tool calls, past TOOL_CALL_BUDGET (25)
    PROBE.ping = True  # the parent's next call is checked against the limit

    events = await _run(parent="call_helpers")

    assert PROBE.entered == 30
    assert {e.status for e in _named(events, DelegationEnd)} == {"succeeded"}
    assert [c.name for c in _calls(events)].count("ping") == 1
    assert not _named(events, FailureEvent)


async def test_an_assigned_subagent_role_builds_the_childs_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[ModelConfig] = []

    async def child_only(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        yield {0: DeltaToolCall(name="final_result", json_args='{"answer": "role"}')}

    def fake_build(config: ModelConfig) -> FunctionModel:
        built.append(config)
        if config.model == "child-model":
            return FunctionModel(stream_function=child_only)
        return FunctionModel(stream_function=_script)

    patch_build_model(monkeypatch, fake_build)
    role = ModelConfig(model="child-model", api_key="k", base_url="http://child/")

    events = await _run(roles={"subagent:helper": role})

    assert built == [_request().roles["chat"], role]
    (end,) = _named(events, DelegationEnd)
    assert end.output == {"answer": "role"}


async def test_without_a_subagent_role_the_child_runs_on_the_parent_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[ModelConfig] = []

    def only_parent(config: ModelConfig) -> FunctionModel:
        built.append(config)
        return FunctionModel(stream_function=_script)

    patch_build_model(monkeypatch, only_parent)

    events = await _run(roles={"title": ModelConfig(model="t", base_url="http://t/")})

    assert [c.model for c in built] == ["claude-sonnet-4-5"]
    (end,) = _named(events, DelegationEnd)
    assert end.output == {"answer": "found"}
