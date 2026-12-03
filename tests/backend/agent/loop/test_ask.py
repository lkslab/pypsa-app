"""The terminal `ask` tool: a batch of questions that ends the turn."""

import dataclasses
import json

import pytest
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from pypsa_app.backend.schemas.questions import AskPart
from pypsa_app.backend.schemas.turn import RecordedEntry
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.agent.turn_sink import History, NewPart
from pypsa_app.backend.services.study.specs import required_keys
from tests.backend.agent.loop.helpers import (
    _created,
    _exec_request,
)
from tests.support.agent import collect_events, of
from tests.support.agent_llm import patch_build_model
from tests.support.agent_services import stub_service


def _args(*keys: str, options: int = 2) -> str:
    return json.dumps(
        {
            "questions": [
                {
                    "kind": "choice",
                    "key": key,
                    "question": f"Which {key}?",
                    "options": [
                        {"value": f"v{i}", "label": f"V{i}"} for i in range(options)
                    ],
                }
                for key in keys
            ]
        }
    )


def _output_names(info: AgentInfo) -> set[str]:
    return {t.name for t in info.output_tools}


def _profile_keys() -> tuple[str, ...]:
    """The keys of the test project, which has no model bound."""
    return required_keys(None)


async def test_ask_ends_the_turn_with_one_ask_part(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _profile_keys()
    assert keys
    requests = 0

    async def stream_model(messages, info: AgentInfo):
        nonlocal requests
        requests += 1
        yield {0: DeltaToolCall(name="ask", json_args=_args(keys[1], "other"))}

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request(skills=["study"]))

    assert requests == 1
    asks = [e.part for e in of(events, NewPart) if isinstance(e.part, AskPart)]
    assert len(asks) == 1
    first, second = asks[0].questions
    assert (first.position, first.total) == (2, len(keys))
    assert (second.position, second.total) == (None, None)
    assert first.id != second.id


async def test_duplicate_key_retries_with_the_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    retries: list[str] = []

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="ask", json_args=_args("x", "x"))}
        elif not retries:
            retries.append(str(messages[-1].parts[0].content))
            yield {0: DeltaToolCall(name="ask", json_args=_args("x", "y"))}
        else:
            yield "unreachable"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request(skills=["study"]))

    assert "duplicate" in retries[0]
    assert len([e for e in of(events, NewPart) if isinstance(e.part, AskPart)]) == 1


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        (_args(*"abcdef"), "at most 5 questions"),
        (_args("x", options=1), "2 to 4 options"),
        (_args("x", options=5), "2 to 4 options"),
    ],
    ids=["six-questions", "one-option", "five-options"],
)
async def test_batch_outside_the_limits_retries_with_the_reason(
    monkeypatch: pytest.MonkeyPatch, bad: str, reason: str
) -> None:
    retries: list[str] = []

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="ask", json_args=bad)}
        elif not retries:
            retries.append(str(messages[-1].parts[0].content))
            yield {0: DeltaToolCall(name="ask", json_args=_args("x"))}
        else:
            yield "unreachable"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request(skills=["study"]))

    assert reason in retries[0]
    assert len([e for e in of(events, NewPart) if isinstance(e.part, AskPart)]) == 1


async def test_without_study_ask_is_offered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    infos: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request())

    assert "ask" in _output_names(infos[0])


async def test_without_study_a_spec_key_question_has_no_position(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = _profile_keys()

    async def stream_model(messages, info: AgentInfo):
        yield {0: DeltaToolCall(name="ask", json_args=_args(keys[0], "other"))}

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    (part,) = [e.part for e in of(events, NewPart) if isinstance(e.part, AskPart)]
    assert [(q.position, q.total) for q in part.questions] == [(None, None)] * 2


async def test_after_a_halt_ask_is_not_offered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_service(monkeypatch, turn_actions, "start_session_run", returns=_created("c"))
    infos: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        infos.append(info)
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml"})
            yield {0: DeltaToolCall(name="run_config", json_args=args)}
        else:
            yield "Dispatched."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request(skills=["study"]))

    assert "ask" in _output_names(infos[0])
    assert "ask" not in _output_names(infos[1])


async def test_history_replays_without_a_dangling_tool_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def first(messages, info: AgentInfo):
        yield {0: DeltaToolCall(name="ask", json_args=_args("x"))}

    patch_build_model(monkeypatch, FunctionModel(stream_function=first))
    events = await collect_events(_exec_request(skills=["study"]))
    recorded = of(events, History)[0].messages
    kinds = [p["part_kind"] for m in recorded for p in m["parts"]]
    assert "tool-call" in kinds
    assert "tool-return" in kinds

    seen: list[list] = []

    async def second(messages, info: AgentInfo):
        seen.append(messages)
        yield "thanks"

    patch_build_model(monkeypatch, FunctionModel(stream_function=second))
    turn = dataclasses.replace(
        _exec_request(skills=["study"]),
        prompt="my answer",
        history=[RecordedEntry(messages=recorded)],
    )
    await collect_events(turn)
    assert seen
    parts = [part for m in seen[0] for part in m.parts]
    called = {p.tool_call_id for p in parts if p.part_kind == "tool-call"}
    returned = {p.tool_call_id for p in parts if p.part_kind == "tool-return"}
    assert called
    assert called == returned


async def test_ask_in_the_response_of_a_halt_places_no_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_service(monkeypatch, turn_actions, "start_session_run", returns=_created("c"))

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            args = json.dumps({"configfile": "config.yaml"})
            yield {
                0: DeltaToolCall(name="run_config", json_args=args),
                1: DeltaToolCall(name="ask", json_args=_args("x")),
            }
        else:
            yield "Dispatched."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request(skills=["study"]))

    assert not [e for e in of(events, NewPart) if isinstance(e.part, AskPart)]
