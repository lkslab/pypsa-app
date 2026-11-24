"""`run_subagent` runs a subagent in-process, seen through `turn_events`."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar

import pytest
from pydantic import BaseModel
from pydantic_ai import RunContext
from pydantic_ai.messages import ModelMessage, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import effects, subagents
from pypsa_app.backend.agent.loop import turn_deps, turn_events
from pypsa_app.backend.agent.subagents import (
    SALVAGE_PROMPT,
    Brief,
    BriefRefused,
    ReviewTarget,
    SubagentDeps,
    define,
)
from pypsa_app.backend.agent.tree import load_tree
from pypsa_app.backend.schemas.agent import ToolCallPart
from pypsa_app.backend.schemas.study import BundleReview, NotReviewable
from pypsa_app.backend.schemas.turn import ModelConfig
from pypsa_app.backend.services.agent.turn_input import TurnInput
from pypsa_app.backend.services.agent.turn_sink import (
    DelegationEnd,
    Failed,
    History,
    NewPart,
    ToolResult,
    TurnSignal,
    Usage,
)
from runner.calls.executor import LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.calls.runtime import CallSurface
from runner.envstore import DisabledEnvs
from tests.support.agent import make_turn, of, tool_calls
from tests.support.agent_llm import patch_build_model
from tests.support.settings import settings_override

FIXTURES = Path(__file__).parents[2] / "fixtures" / "context"


class HelperOutput(BaseModel):
    answer: str


class _Probe:
    """What the scripted child tool observes and how the models behave."""

    child = "answer"  # answer | loop | text | raise
    salvage = "answer"  # answer | text
    salvaged = 0  # requests the wind-down run made
    parent = "one"
    inside = 0
    peak = 0
    entered = 0
    cancelled = False
    fan = 6
    looks = 1  # tool calls each child makes before answering
    ping = False  # the parent makes one more tool call after its first
    review = "reviewed"  # reviewed | partial | not_reviewable | loop (reviewer child)
    prompts: ClassVar[list[str]] = []  # the first user prompt each child saw

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.full = asyncio.Event()  # set once four children are inside `look`

    def delegations(self) -> int:
        """How many `delegate` calls the parent's first response makes."""
        return self.fan if self.parent == "fan_out" else 1


PROBE = _Probe()


async def look(ctx: RunContext[SubagentDeps], where: str) -> str:
    PROBE.inside += 1
    PROBE.entered += 1
    PROBE.peak = max(PROBE.peak, PROBE.inside)
    try:
        if PROBE.parent == "forever":
            await PROBE.gate.wait()
        if PROBE.parent == "fan_out":
            if PROBE.inside >= 4:
                PROBE.full.set()
            async with asyncio.timeout(10):
                await PROBE.full.wait()
        await asyncio.sleep(0)
    except asyncio.CancelledError:
        PROBE.cancelled = True
        raise
    finally:
        PROBE.inside -= 1
    return f"saw {where}"


_helper_tools: FunctionToolset[Any] = FunctionToolset(id="helper")
effects.tool(_helper_tools, touches=frozenset())(look)

HELPER = define(
    load_tree(FIXTURES / "valid"),
    "helper",
    output_type=HelperOutput,
    toolsets=[_helper_tools],
    requires=(),
)

PING_TOOL = "load_skill"  # an always-available primary tool, no database


def _returns(messages: list[ModelMessage]) -> int:
    return sum(isinstance(p, ToolReturnPart) for m in messages for p in m.parts)


def _winding_down(messages: list[ModelMessage]) -> bool:
    return any(
        isinstance(p, UserPromptPart) and p.content == SALVAGE_PROMPT
        for m in messages
        for p in m.parts
    )


def _first_prompt(messages: list[ModelMessage]) -> str:
    return next(
        str(p.content)
        for m in messages
        for p in m.parts
        if isinstance(p, UserPromptPart)
    )


async def _script(
    messages: list[ModelMessage], info: AgentInfo
) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
    names = {t.name for t in info.function_tools}
    returns = _returns(messages)
    outputs = {t.name for t in info.output_tools}
    if "final_result_BundleReview" in outputs:
        PROBE.prompts.append(_first_prompt(messages))
        if PROBE.review == "loop" and not _winding_down(messages):
            yield {0: DeltaToolCall(name="look", json_args='{"where": "here"}')}
        elif PROBE.review == "not_reviewable":
            yield {
                0: DeltaToolCall(
                    name="final_result_NotReviewable",
                    json_args='{"outcome": "not_reviewable", "reason": "empty"}',
                )
            }
        else:
            yield {
                0: DeltaToolCall(
                    name="final_result_BundleReview",
                    json_args='{"plain_summary": "all good", "dry_run_ok": true}',
                )
            }
    elif _winding_down(messages):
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
        elif PROBE.child == "loop" or returns < PROBE.looks:
            yield {0: DeltaToolCall(name="look", json_args='{"where": "here"}')}
        else:
            yield {
                0: DeltaToolCall(name="final_result", json_args='{"answer": "found"}')
            }
    elif returns == 0:
        count = PROBE.delegations()
        brief = "forever" if PROBE.parent == "forever" else "dig"
        yield {
            i: DeltaToolCall(
                name="delegate",
                json_args=json.dumps(
                    {"agent": "helper", "brief": brief if count == 1 else str(i)}
                ),
            )
            for i in range(count)
        }
    elif returns == PROBE.delegations() and PROBE.ping:
        yield {0: DeltaToolCall(name=PING_TOOL, json_args='{"skill": "study"}')}
    else:
        yield "all done"


@pytest.fixture(autouse=True)
def _scripted_model(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_build_model(monkeypatch, FunctionModel(stream_function=_script))


def _register_helper(monkeypatch: pytest.MonkeyPatch, spec: Any) -> None:
    monkeypatch.setitem(subagents.REGISTRY, "helper", spec)


@pytest.fixture(autouse=True)
def _helper_registered(monkeypatch: pytest.MonkeyPatch) -> None:
    _register_helper(monkeypatch, HELPER)


@pytest.fixture(autouse=True)
def _reset() -> None:
    global PROBE
    PROBE = _Probe()
    PROBE.prompts = []


def _request() -> TurnInput:
    return make_turn(
        prompt="delegate please",
        model=ModelConfig(model="claude-sonnet-4-5", api_key="k", base_url="http://x/"),
    )


def _events(turn: TurnInput) -> Any:
    deps = turn_deps(
        turn, CallSurface(LocalExecutor("pixi", WorkdirLocks()), DisabledEnvs())
    )
    return turn_events(turn, deps)


async def _run(
    parent: str = "one",
    child: str = "answer",
) -> list[TurnSignal]:
    PROBE.parent = parent
    PROBE.child = child
    return [e async for e in _events(_request())]


def _named[T](events: list[TurnSignal], kind: type[T]) -> list[T]:
    return of(events, kind)


def _calls(events: list[TurnSignal]) -> list[ToolCallPart]:
    return tool_calls(events)


def _call(events: list[TurnSignal], name: str) -> ToolCallPart:
    return next(c for c in _calls(events) if c.name == name)


def _result(events: list[TurnSignal], name: str) -> ToolResult:
    """The result of the first call to the tool `name`, matched by call id."""
    call_id = _call(events, name).id
    return next(r for r in of(events, ToolResult) if r.id == call_id)


async def test_child_tool_events_are_tagged_and_precede_the_parent_result() -> None:
    events = await _run()

    call = _call(events, "delegate")
    child = [c for c in _calls(events) if c.agent == "helper"]
    assert [c.name for c in child] == ["look"]
    assert all(c.parent_id == call.id for c in child)
    assert all(c.agent is None for c in _calls(events) if c.name == "delegate")
    child_result = _result(events, "look")
    parent_result = _result(events, "delegate")
    assert (
        events.index(NewPart(child[0]))
        < events.index(child_result)
        < events.index(parent_result)
    )
    assert "final_result" not in {c.name for c in _calls(events)}


async def test_result_summary_carries_the_typed_output() -> None:
    events = await _run()

    assert "found" in _result(events, "delegate").summary
    (end,) = _named(events, DelegationEnd)
    assert end.status == "succeeded"
    assert end.output == {"answer": "found"}
    assert end.error is None
    assert end.requests == 2


async def test_one_delegation_end_with_typed_fields_and_no_start() -> None:
    events = await _run()

    (end,) = _named(events, DelegationEnd)
    call = _call(events, "delegate")
    assert end.agent == "helper"
    assert end.parent_call_id == call.id
    assert end.input == {"brief": "dig"}
    assert end.call_id
    assert isinstance(end.started_at, datetime)
    # The child's tool call precedes the end, which precedes the parent's result.
    assert events.index(NewPart(_call(events, "look"))) < events.index(end)
    assert events.index(end) < events.index(_result(events, "delegate"))


async def test_request_limit_exhaustion_salvages_a_partial_output() -> None:
    events = await _run(child="loop")

    (end,) = _named(events, DelegationEnd)
    assert end.status == "succeeded"
    assert end.output == {"answer": "partly"}
    assert end.error is None
    assert end.requests == 11
    assert PROBE.salvaged == 1
    assert "partly" in _result(events, "delegate").summary
    (usage,) = _named(events, Usage)
    assert usage.input_tokens >= end.input_tokens > 0


async def test_a_salvage_without_output_fails_the_delegation() -> None:
    PROBE.salvage = "text"

    events = await _run(child="loop")

    (end,) = _named(events, DelegationEnd)
    assert end.status == "failed"
    assert end.output is None
    assert end.error
    assert end.requests > 10
    assert "failed" in _result(events, "delegate").summary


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
    assert _named(events, Usage)


async def test_fan_out_never_runs_more_than_four_children_at_once() -> None:
    events = await _run(parent="fan_out")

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


async def test_raising_child_model_is_a_failure_with_its_message() -> None:
    events = await _run(child="raise")

    (end,) = _named(events, DelegationEnd)
    assert end.status == "failed"
    assert end.error is not None
    assert "child model exploded" in end.error
    assert "child model exploded" in _result(events, "delegate").summary


async def test_closing_the_stream_cancels_the_childs_tool() -> None:
    PROBE.parent = "forever"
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
    assert "delegate" in tool_names
    assert "look" not in tool_names
    assert "final_result" not in tool_names
    assert "found" in json.dumps(history.messages)


async def test_children_past_the_default_request_limit_do_not_trip_the_parent() -> None:
    # 20 children x 3 requests: past pydantic-ai's default 50, under the tree's 80
    PROBE.fan = 20
    PROBE.looks = 2

    events = await _run(parent="fan_out")

    ends = _named(events, DelegationEnd)
    assert len(ends) == 20
    assert {e.status for e in ends} == {"succeeded"}
    assert sum(e.requests for e in ends) > 50
    assert not _named(events, Failed)


async def test_child_tool_calls_do_not_count_against_the_parents_tool_budget() -> None:
    PROBE.fan = 20  # 20 delegations stay inside TOOL_CALL_BUDGET (25) ...
    PROBE.looks = 2  # ... while their 40 child tool calls would not
    PROBE.ping = True  # the parent's next call is checked against the limit

    events = await _run(parent="fan_out")

    assert PROBE.entered == 40
    assert {e.status for e in _named(events, DelegationEnd)} == {"succeeded"}
    assert [c.name for c in _calls(events)].count(PING_TOOL) == 1
    assert not _named(events, Failed)


async def test_the_child_runs_on_the_parent_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[ModelConfig] = []

    def only_parent(config: ModelConfig) -> FunctionModel:
        built.append(config)
        return FunctionModel(stream_function=_script)

    patch_build_model(monkeypatch, only_parent)

    events = await _run()

    assert [c.model for c in built] == ["claude-sonnet-4-5"]
    (end,) = _named(events, DelegationEnd)
    assert end.output == {"answer": "found"}


TARGET = ReviewTarget(
    study_id=uuid.UUID("33333333-3333-3333-3333-333333333333"), bundle_hash="h1"
)


def _register_reviewer(
    monkeypatch: pytest.MonkeyPatch, brief: subagents.BriefBuilder | None
) -> None:
    spec = define(
        load_tree(FIXTURES / "valid"),
        "helper",
        output_type=BundleReview | NotReviewable,
        toolsets=[_helper_tools],
        requires=(),
        brief=brief,
    )
    _register_helper(monkeypatch, spec)


async def _builds(ctx: RunContext[Any], prose: str) -> Brief:
    return Brief(f"built from {prose}", review_target=TARGET)


async def test_a_brief_builders_text_reaches_the_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _register_reviewer(monkeypatch, _builds)

    events = await _run()

    assert PROBE.prompts == ["built from dig"]
    (end,) = _named(events, DelegationEnd)
    assert end.input == {"brief": "built from dig"}


async def test_without_a_builder_the_brief_is_the_prose(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _register_reviewer(monkeypatch, None)

    events = await _run()

    assert PROBE.prompts == ["dig"]
    (end,) = _named(events, DelegationEnd)
    assert end.input == {"brief": "dig"}
    assert end.study_review is None


async def test_a_refused_brief_returns_the_error_and_runs_no_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def refuse(ctx: RunContext[Any], prose: str) -> Brief:
        raise BriefRefused("no open study")

    _register_reviewer(monkeypatch, refuse)

    events = await _run()

    assert PROBE.prompts == []
    assert not _named(events, DelegationEnd)
    assert "no open study" in _result(events, "delegate").summary


async def test_a_complete_review_carries_the_write_for_the_sink(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _register_reviewer(monkeypatch, _builds)

    events = await _run()

    (end,) = _named(events, DelegationEnd)
    assert end.study_review is not None
    assert end.study_review.study_id == TARGET.study_id
    assert end.study_review.bundle_hash == "h1"
    assert end.study_review.review["plain_summary"] == "all good"


@pytest.mark.parametrize("mode", ["partial", "not_reviewable"])
async def test_a_partial_or_unreviewable_result_stores_nothing(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    _register_reviewer(monkeypatch, _builds)
    PROBE.review = "loop" if mode == "partial" else mode

    events = await _run()

    (end,) = _named(events, DelegationEnd)
    assert end.status == "succeeded"
    assert end.study_review is None


def _no_child_model(config: ModelConfig) -> FunctionModel:
    if config.model == "broken-model":
        msg = "no model"
        raise RuntimeError(msg)
    return FunctionModel(stream_function=_script)


async def test_a_failed_review_stores_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    _register_reviewer(monkeypatch, _builds)
    patch_build_model(monkeypatch, _no_child_model)
    settings_override(mode="server", agent_subagent_models={"helper": "broken-model"})

    events = await _run()

    (end,) = _named(events, DelegationEnd)
    assert end.status == "failed"
    assert end.study_review is None


async def test_the_setting_picks_a_different_model_for_the_named_subagent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[ModelConfig] = []

    def record(config: ModelConfig) -> FunctionModel:
        built.append(config)
        return FunctionModel(stream_function=_script)

    patch_build_model(monkeypatch, record)
    settings_override(mode="server", agent_subagent_models={"helper": "cheap-model"})

    await _run()

    assert [(c.model, c.api_key, c.base_url) for c in built] == [
        ("claude-sonnet-4-5", "k", "http://x/"),
        ("cheap-model", "k", "http://x/"),
    ]
