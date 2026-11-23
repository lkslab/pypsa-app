"""The loop's SSE events: turn events and the recorded history."""

import uuid

import pytest
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.models import AgentMessage, AgentSession
from pypsa_app.backend.schemas.turn import (
    RecordedEntry,
    TextEntry,
)
from pypsa_app.backend.services.agent.history import build_history
from pypsa_app.backend.services.agent.turn_sink import (
    Failed,
    History,
    NewPart,
    TextDelta,
    ToolResult,
    Usage,
)
from tests.backend.agent.loop.helpers import _exec_request, _request, _stub_networks
from tests.support.agent import collect_events, of, tool_calls
from tests.support.agent_llm import patch_build_model


async def test_plain_text_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    async def stream_model(messages, info: AgentInfo):
        yield "Hello "
        yield "there"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_request())
    text_deltas = of(events, TextDelta)
    assert len(text_deltas) > 1
    assert "".join(d.delta for d in text_deltas) == "Hello there"
    assert isinstance(events[-1], Usage)
    assert isinstance(events[-2], History)


async def test_tool_call_turn_emits_tool_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_networks(monkeypatch)

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="list_networks", json_args="{}")}
        else:
            yield "You have one network."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    calls = tool_calls(events)
    assert [c.name for c in calls] == ["list_networks"]
    results = of(events, ToolResult)
    assert [r.id for r in results] == [calls[0].id]
    assert results[0].touched == []
    assert events.index(NewPart(calls[0])) < events.index(results[0])


async def test_tool_calling_turn_emits_one_history_event_with_call_and_return(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="list_networks", json_args="{}")}
        else:
            yield "You have one network."

    _stub_networks(monkeypatch)

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    history_events = of(events, History)
    assert len(history_events) == 1
    messages = history_events[0].messages
    part_kinds = {
        part["part_kind"] for message in messages for part in message["parts"]
    }
    assert "tool-call" in part_kinds
    assert "tool-return" in part_kinds
    # Emitted right before usage, per the wire contract.
    assert events.index(history_events[0]) == events.index(of(events, Usage)[0]) - 1


async def test_recorded_history_carries_no_instructions_but_the_wire_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[str | None] = []

    async def stream_model(messages, info: AgentInfo):
        sent.append(messages[-1].instructions)
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="list_networks", json_args="{}")}
        else:
            yield "You have one network."

    _stub_networks(monkeypatch)

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    assert len(sent) == 2
    assert all(text and TREE.primary in text for text in sent)
    messages = of(events, History)[0].messages
    requests = [m for m in messages if m["kind"] == "request"]
    assert len(requests) == 2
    assert all(m["instructions"] is None for m in requests)


async def test_replaying_recorded_history_hands_tool_return_to_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second turn replaying a RecordedEntry must see the prior tool call/return."""

    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="list_networks", json_args="{}")}
        else:
            yield "You have one network."

    _stub_networks(monkeypatch)

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    first_events = await collect_events(_exec_request())

    recorded_messages = of(first_events, History)[0].messages

    received: list[list] = []

    async def stream_model_2(messages, info: AgentInfo):
        received.append(list(messages))
        yield "Understood."

    request = _request(
        prompt="anything else?",
        history=[RecordedEntry(messages=recorded_messages)],
    )
    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model_2))
    await collect_events(request)

    assert received, "the second turn never reached the model"
    seen_parts = [part.part_kind for m in received[0] for part in m.parts]
    assert "tool-call" in seen_parts
    assert "tool-return" in seen_parts


async def test_text_entry_history_becomes_user_and_assistant_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = _request(
        prompt="and then?",
        history=[
            TextEntry(role="user", content="earlier question"),
            TextEntry(role="assistant", content="earlier answer"),
        ],
    )
    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(request)

    assert received
    seen = received[0]
    # Two history messages plus the new prompt request.
    assert len(seen) == 3
    assert seen[0].parts[0].content == "earlier question"
    assert seen[1].parts[0].content == "earlier answer"
    assert seen[2].parts[0].content == "and then?"


async def test_invalid_recorded_history_yields_a_failure_and_no_done() -> None:
    request = _request(history=[RecordedEntry(messages=[{"not": "a valid message"}])])

    events = await collect_events(request)

    assert [f.failure.kind for f in of(events, Failed)] == ["provider"]
    assert isinstance(events[-1], Failed)


def test_to_history_maps_a_summary_to_one_user_request() -> None:
    from pydantic_ai.messages import ModelRequest

    from pypsa_app.backend.agent.loop import to_history
    from pypsa_app.backend.schemas.turn import SummaryEntry

    [message] = to_history([SummaryEntry(content="we chose the 2030 case")])

    assert isinstance(message, ModelRequest)
    [part] = message.parts
    assert part.content == TREE.render(
        "compacted-history", summary="we chose the 2030 case"
    )  # type: ignore[union-attr]
    assert "we chose the 2030 case" in part.content  # type: ignore[union-attr]


def _answered_session(text: str) -> AgentSession:
    answers = [
        {"type": "answer", "question_id": "q1", "key": "solver", "values": ["highs"]},
        {"type": "answer", "question_id": "q2", "key": "horizon", "values": []},
        {"type": "answer", "question_id": "q3", "key": "region", "values": []},
    ]
    parts = [*answers, {"type": "text", "text": text}] if text else answers
    earlier = AgentMessage(
        id=uuid.uuid4(), role="user", parts={"version": 1, "parts": parts}
    )
    final = AgentMessage(
        id=uuid.uuid4(),
        role="user",
        parts={"version": 1, "parts": [{"type": "text", "text": "go on"}]},
    )
    session = AgentSession()
    session.messages = [earlier, final]
    return session


def test_history_renders_answer_parts_as_text() -> None:
    history = build_history(_answered_session("about ten years"))
    assert history == [
        {
            "kind": "text",
            "role": "user",
            "content": (
                "Answer to the solver question: highs\n"
                "The horizon, region questions, in their own words: about ten years"
            ),
        }
    ]


def test_history_marks_unpicked_answers_with_none_given() -> None:
    history = build_history(_answered_session(""))
    assert history[0]["content"].endswith(
        "The horizon, region questions, in their own words: none given"
    )
