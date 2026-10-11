"""`delegate` runs a subagent in-process under the turn, seen through `turn_events`."""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import respx
from pydantic import BaseModel
from pydantic_ai import RunContext
from pydantic_ai.messages import ModelMessage, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.toolsets import FunctionToolset

from agent.context import load_tree
from agent.deps import TurnDeps
from agent.loop import turn_events
from agent.subagents import (
    SALVAGE_PROMPT,
    Delegated,
    DelegationFailure,
    SubagentDeps,
    define,
    delegate,
    render_prompt,
)
from agent.tools import agent
from agent_contract.schemas import AppConfig, ModelConfig, TurnRequest

FIXTURES = Path(__file__).parent / "fixtures" / "context"


class HelperInput(BaseModel):
    task: str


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


async def look(ctx: RunContext[SubagentDeps[HelperInput]], where: str) -> str:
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
    input_type=HelperInput,
    output_type=HelperOutput,
    toolsets=[FunctionToolset([look])],
)


async def call_helper(
    ctx: RunContext[TurnDeps], task: str
) -> HelperOutput | DelegationFailure:
    result = await delegate(HELPER, HelperInput(task=task), ctx)
    return result.output if isinstance(result, Delegated) else result


async def call_helpers(ctx: RunContext[TurnDeps], n: int) -> list[str]:
    results = await asyncio.gather(
        *(delegate(HELPER, HelperInput(task=str(i)), ctx) for i in range(n))
    )
    return [
        r.status if isinstance(r, DelegationFailure) else r.output.answer
        for r in results
    ]


async def call_helper_forever(ctx: RunContext[TurnDeps]) -> str:
    result = await delegate(HELPER, HelperInput(task="forever"), ctx)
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
def _reset() -> None:
    global PROBE
    PROBE = _Probe()


def _request(roles: dict[str, ModelConfig] | None = None) -> TurnRequest:
    return TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt="delegate please",
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5", api_key="k", base_url="http://x/"
            ),
            **(roles or {}),
        },
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
    )


def _model() -> Any:
    return agent.override(
        model=FunctionModel(stream_function=_script), toolsets=[PARENT_TOOLS]
    )


async def _run(
    parent: str = "call_helper",
    child: str = "answer",
    roles: dict[str, ModelConfig] | None = None,
) -> list[tuple[str, dict]]:
    PROBE.parent = parent
    PROBE.child = child
    with _model():
        return [e async for e in turn_events(_request(roles))]


def _named(events: list[tuple[str, dict]], name: str) -> list[dict]:
    return [d for n, d in events if n == name]


@respx.mock
async def test_child_tool_events_are_tagged_and_precede_the_parent_result() -> None:
    events = await _run()

    call = next(d for n, d in events if n == "tool-call" and d["name"] == "call_helper")
    child = [
        (i, n, d)
        for i, (n, d) in enumerate(events)
        if d.get("agent") == "helper" and n in {"tool-call", "tool-result"}
    ]
    assert [(n, d["name"]) for _, n, d in child] == [
        ("tool-call", "look"),
        ("tool-result", "look"),
    ]
    assert all(d["parent_id"] == call["id"] for _, _, d in child)
    parent_result = next(
        i
        for i, (n, d) in enumerate(events)
        if n == "tool-result" and d["name"] == "call_helper"
    )
    assert all(i < parent_result for i, _, _ in child)
    assert not [d for d in _named(events, "tool-call") if d["name"] == "final_result"]
    assert not [d for d in _named(events, "tool-result") if d["name"] == "final_result"]


@respx.mock
async def test_result_summary_carries_the_typed_output() -> None:
    events = await _run()

    result = next(
        d for n, d in events if n == "tool-result" and d["name"] == "call_helper"
    )
    assert "found" in result["summary"]
    (end,) = _named(events, "delegation-end")
    assert end["status"] == "succeeded"
    assert end["output"] == {"answer": "found"}
    assert end["error"] is None
    assert end["partial"] is False
    assert end["usage"]["requests"] == 2


@respx.mock
async def test_one_start_and_one_end_with_matching_ids() -> None:
    events = await _run()

    (start,) = _named(events, "delegation-start")
    (end,) = _named(events, "delegation-end")
    call = next(d for n, d in events if n == "tool-call" and d["name"] == "call_helper")
    assert start["id"] == end["id"]
    assert start["agent"] == "helper"
    assert start["parent_id"] == call["id"]
    assert start["input"] == {"task": "dig"}
    assert end["agent"] == "helper"
    assert end["parent_id"] == call["id"]
    assert end["input"] == {"task": "dig"}
    assert end["started_at"]
    order = [n for n, _ in events]
    assert order.index("delegation-start") < order.index("delegation-end")


@respx.mock
async def test_request_limit_exhaustion_salvages_a_partial_output() -> None:
    events = await _run(child="loop")

    (end,) = _named(events, "delegation-end")
    assert end["status"] == "succeeded"
    assert end["partial"] is True
    assert end["output"] == {"answer": "partly"}
    assert end["error"] is None
    assert end["usage"]["requests"] == 11
    assert PROBE.salvaged == 1
    result = next(
        d for n, d in events if n == "tool-result" and d["name"] == "call_helper"
    )
    assert "partly" in result["summary"]
    (usage,) = _named(events, "usage")
    assert usage["input_tokens"] >= end["usage"]["input_tokens"] > 0
    assert len(_named(events, "done")) == 1


@respx.mock
async def test_a_salvage_without_output_fails_the_delegation() -> None:
    PROBE.salvage = "text"

    events = await _run(child="loop")

    (end,) = _named(events, "delegation-end")
    assert end["status"] == "failed"
    assert end["partial"] is False
    assert end["output"] is None
    assert end["error"]
    assert end["usage"]["requests"] > 10
    result = next(
        d for n, d in events if n == "tool-result" and d["name"] == "call_helper"
    )
    assert "failed" in result["summary"]
    assert len(_named(events, "done")) == 1


@respx.mock
async def test_tree_budget_fails_the_child_and_the_turn_still_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("agent.deps.TREE_REQUEST_BUDGET", 5)

    events = await _run(child="loop")

    (end,) = _named(events, "delegation-end")
    assert end["status"] == "failed"
    assert "Request budget of 5" in end["error"]
    assert PROBE.salvaged == 0
    assert len(_named(events, "done")) == 1


@respx.mock
async def test_fan_out_never_runs_more_than_four_children_at_once() -> None:
    events = await _run(parent="call_helpers")

    assert PROBE.peak == 4
    assert PROBE.entered == 6
    assert len(_named(events, "delegation-start")) == 6
    ends = _named(events, "delegation-end")
    assert len(ends) == 6
    assert {e["status"] for e in ends} == {"succeeded"}
    assert {e["id"] for e in ends} == {
        d["id"] for d in _named(events, "delegation-start")
    }


@respx.mock
async def test_plain_text_child_is_a_failure() -> None:
    events = await _run(child="text")

    (end,) = _named(events, "delegation-end")
    assert end["status"] == "failed"
    assert end["error"]
    assert len(_named(events, "done")) == 1


@respx.mock
async def test_raising_child_model_is_a_failure_with_its_message() -> None:
    events = await _run(child="raise")

    (end,) = _named(events, "delegation-end")
    assert end["status"] == "failed"
    assert "child model exploded" in end["error"]
    result = next(
        d for n, d in events if n == "tool-result" and d["name"] == "call_helper"
    )
    assert "child model exploded" in result["summary"]


@respx.mock
async def test_closing_the_stream_cancels_the_childs_tool() -> None:
    PROBE.parent = "call_helper_forever"
    with _model():
        stream = turn_events(_request())
        async for name, data in stream:
            if name == "tool-call" and data["name"] == "look":
                break
        await stream.aclose()
    await asyncio.sleep(0)

    assert PROBE.cancelled
    assert PROBE.inside == 0


@respx.mock
async def test_history_holds_the_delegating_call_and_not_the_childs_transcript() -> (
    None
):
    events = await _run()

    (history,) = _named(events, "history")
    tool_names = {
        part["tool_name"]
        for message in history["messages"]
        for part in message["parts"]
        if part["part_kind"] in {"tool-call", "tool-return"}
    }
    assert "call_helper" in tool_names
    assert "look" not in tool_names
    assert "final_result" not in tool_names
    assert "found" in json.dumps(history["messages"])


def test_render_prompt_lists_only_the_fields_the_caller_set() -> None:
    class Wide(BaseModel):
        a: str
        b: int = 3

    assert render_prompt(Wide(a="x")) == "a: x"
    assert render_prompt(Wide(a="x", b=4)) == "a: x\nb: 4"


@respx.mock
async def test_children_past_the_default_request_limit_do_not_trip_the_parent() -> None:
    # 60 child requests: past pydantic-ai's default 50, under the tree's 80
    PROBE.fan = 30

    events = await _run(parent="call_helpers")

    ends = _named(events, "delegation-end")
    assert len(ends) == 30
    assert {e["status"] for e in ends} == {"succeeded"}
    assert sum(e["usage"]["requests"] for e in ends) > 50
    assert len(_named(events, "done")) == 1
    assert not _named(events, "error")


@respx.mock
async def test_child_tool_calls_do_not_count_against_the_parents_tool_budget() -> None:
    PROBE.fan = 30  # 30 child tool calls, past TOOL_CALL_BUDGET (25)
    PROBE.ping = True  # the parent's next call is checked against the limit

    events = await _run(parent="call_helpers")

    assert PROBE.entered == 30
    assert {e["status"] for e in _named(events, "delegation-end")} == {"succeeded"}
    assert [d["name"] for n, d in events if n == "tool-result"].count("ping") == 1
    assert len(_named(events, "done")) == 1
    assert not _named(events, "error")


@respx.mock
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
        return FunctionModel(stream_function=child_only)

    monkeypatch.setattr("agent.subagents.build_model", fake_build)
    role = ModelConfig(model="child-model", api_key="k", base_url="http://child/")

    events = await _run(roles={"subagent:helper": role})

    assert built == [role]
    (end,) = _named(events, "delegation-end")
    assert end["output"] == {"answer": "role"}


@respx.mock
async def test_without_a_subagent_role_the_child_runs_on_the_parent_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(config: ModelConfig) -> FunctionModel:
        raise AssertionError(config)

    monkeypatch.setattr("agent.subagents.build_model", refuse)

    events = await _run(roles={"title": ModelConfig(model="t", base_url="http://t/")})

    (end,) = _named(events, "delegation-end")
    assert end["output"] == {"answer": "found"}
