"""Turn tracing: one `turn` span per reply, gated on the OTLP endpoint env var.

Driven at the turn-loop seam (`turn_events` with `agent.override(model=...)`,
exactly as test_agent_service_loop does) with an in-memory exporter injected
through `telemetry.configure(exporter=...)`. `Agent.instrument_all` is
process-global, so the autouse fixture resets it and the telemetry singleton
around every test.
"""

import json
from collections.abc import AsyncIterator, Iterator

import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode, get_current_span
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.models.test import TestModel

from agent import telemetry
from agent.loop import turn_events
from agent.plotter import plotter_agent
from agent.schemas import (
    AppConfig,
    ModelConfig,
    ProjectDirInfo,
    TurnRequest,
)
from agent.tools import agent


@pytest.fixture(autouse=True)
def _reset_telemetry() -> Iterator[None]:
    """Instrumentation and the singleton are process-global: reset both."""
    telemetry.reset()
    yield
    telemetry.reset()


SESSION_ID = "sess-1"
MESSAGE_ID = "msg-1"


def _request(prompt: str = "list my networks") -> TurnRequest:
    return TurnRequest(
        session_id=SESSION_ID,
        message_id=MESSAGE_ID,
        prompt=prompt,
        model=ModelConfig(
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com/v1/",
        ),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
    )


def _plot_request() -> TurnRequest:
    return TurnRequest(
        session_id=SESSION_ID,
        message_id=MESSAGE_ID,
        prompt="plot the house assumptions",
        model=ModelConfig(
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com/v1/",
        ),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        project=ProjectDirInfo(
            project_id="dead0000-0000-0000-0000-000000000000",
            workflow_url="http://repo",
            workdir="/nonexistent/projects/dead0000-0000-0000-0000-000000000000",
            # The plot tool is gated on the post-oracle stage.
            stage="post-oracle",
        ),
    )


async def _drain(request: TurnRequest) -> list[tuple[str, dict]]:
    return [e async for e in turn_events(request)]


def _finished(exporter: InMemorySpanExporter) -> list[ReadableSpan]:
    telemetry.configure().force_flush()  # type: ignore[union-attr]
    return list(exporter.get_finished_spans())


def _by_name(spans: list[ReadableSpan], name: str) -> ReadableSpan:
    return next(s for s in spans if s.name == name)


def _parents(span: ReadableSpan) -> int | None:
    return span.parent.span_id if span.parent is not None else None


def _has_ancestor(span: ReadableSpan, ancestor: ReadableSpan, spans) -> bool:
    """Walk parent span ids up to the root, looking for `ancestor`."""
    by_id = {s.context.span_id: s for s in spans}
    current = span
    while current.parent is not None:
        parent = by_id.get(current.parent.span_id)
        if parent is None:
            return False
        if parent.context.span_id == ancestor.context.span_id:
            return True
        current = parent
    return False


async def test_configured_turn_emits_one_turn_span_with_correlation() -> None:
    exporter = InMemorySpanExporter()
    telemetry.configure(exporter=exporter)
    with agent.override(model=TestModel(call_tools=[], custom_output_text="hi")):
        await _drain(_request())
    spans = _finished(exporter)
    turns = [s for s in spans if s.name == telemetry.TURN_SPAN_NAME]
    assert len(turns) == 1
    turn = turns[0]
    assert turn.attributes[telemetry.ATTR_SESSION_ID] == SESSION_ID
    assert turn.attributes[telemetry.ATTR_MESSAGE_ID] == MESSAGE_ID


async def test_pydantic_ai_spans_nest_under_the_turn_span() -> None:
    exporter = InMemorySpanExporter()
    telemetry.configure(exporter=exporter)
    with agent.override(model=TestModel(call_tools=[], custom_output_text="hi")):
        await _drain(_request())
    spans = _finished(exporter)
    turn = _by_name(spans, telemetry.TURN_SPAN_NAME)
    others = [s for s in spans if s.context.span_id != turn.context.span_id]
    assert others
    assert all(_has_ancestor(s, turn, spans) for s in others)
    names = {s.name for s in spans}
    assert "invoke_agent agent" in names
    assert any(n.startswith("chat ") for n in names)


async def test_plot_turn_nests_plotter_under_execute_tool_under_turn() -> None:
    exporter = InMemorySpanExporter()
    telemetry.configure(exporter=exporter)

    def plotter_model_fn(messages: list, info: AgentInfo):
        tool_name = next(
            t.name for t in info.output_tools if t.name.endswith("PlotOutcome")
        )
        from pydantic_ai.messages import ModelResponse, ToolCallPart

        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name=tool_name,
                    args={
                        "card_used": "assumptions",
                        "plot_id": "assumptions",
                        "figure_id": "1-assumptions/figure.png",
                        "interactive_id": "1-assumptions/figure.html",
                        "caption": "House assumptions for the study run.",
                        "params": {},
                        "numbers": {},
                    },
                )
            ]
        )

    async def stream_model(messages, info: AgentInfo) -> AsyncIterator:
        if len(messages) == 1:
            args = json.dumps(
                {
                    "request": "show the house assumptions",
                    "sources": ["8a3a2e6e-0000-0000-0000-000000000000"],
                }
            )
            yield {0: DeltaToolCall(name="plot", json_args=args)}
        else:
            yield "Here is the figure."

    with (
        plotter_agent.override(model=FunctionModel(plotter_model_fn)),
        agent.override(model=FunctionModel(stream_function=stream_model)),
    ):
        await _drain(_plot_request())

    spans = _finished(exporter)
    turn = _by_name(spans, telemetry.TURN_SPAN_NAME)
    execute_plot = _by_name(spans, "execute_tool plot")
    plotter = _by_name(spans, "invoke_agent plotter")
    assert _has_ancestor(execute_plot, turn, spans)
    assert _has_ancestor(plotter, execute_plot, spans)


async def test_chat_span_carries_content_and_request_parameters() -> None:
    exporter = InMemorySpanExporter()
    telemetry.configure(exporter=exporter)
    with agent.override(model=TestModel(call_tools=[], custom_output_text="hi")):
        await _drain(_request())
    spans = _finished(exporter)
    chat = next(s for s in spans if s.name.startswith("chat "))
    assert "gen_ai.system_instructions" in chat.attributes
    assert "gen_ai.tool.definitions" in chat.attributes


async def test_model_runs_inside_a_recording_span_sharing_the_turn_trace() -> None:
    exporter = InMemorySpanExporter()
    telemetry.configure(exporter=exporter)
    captured: dict = {}

    async def capturing(messages, info: AgentInfo) -> AsyncIterator[str]:
        span = get_current_span()
        captured["recording"] = span.is_recording()
        captured["trace_id"] = span.get_span_context().trace_id
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=capturing)):
        await _drain(_request())

    spans = _finished(exporter)
    turn = _by_name(spans, telemetry.TURN_SPAN_NAME)
    assert captured["recording"] is True
    assert captured["trace_id"] == turn.context.trace_id


async def test_raising_model_marks_turn_span_error_and_stream_still_ends() -> None:
    exporter = InMemorySpanExporter()
    telemetry.configure(exporter=exporter)

    async def boom(messages, info: AgentInfo) -> AsyncIterator[str]:
        msg = "rate limited"
        raise RuntimeError(msg)
        yield ""  # pragma: no cover - keeps this an async generator

    with agent.override(model=FunctionModel(stream_function=boom)):
        events = await _drain(_request())

    names = [n for n, _ in events]
    assert names[-1] == "done"
    assert names.count("done") == 1
    assert "error" in names
    spans = _finished(exporter)
    turn = _by_name(spans, telemetry.TURN_SPAN_NAME)
    assert turn.status.status_code == StatusCode.ERROR


async def test_env_unset_configures_nothing_and_leaves_no_recording_span() -> None:
    assert telemetry.configure() is None
    captured: dict = {}

    async def capturing(messages, info: AgentInfo) -> AsyncIterator[str]:
        captured["recording"] = get_current_span().is_recording()
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=capturing)):
        events = await _drain(_request())

    assert events[-1][0] == "done"
    assert captured["recording"] is False


async def test_endpoint_set_decides_once_and_returns_the_same_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:4318")
    telemetry.reset()
    provider = telemetry.configure()
    assert provider is not None
    assert telemetry.configure() is provider


async def test_reset_then_reconfigure_routes_spans_to_the_new_exporter() -> None:
    first = InMemorySpanExporter()
    telemetry.configure(exporter=first)
    telemetry.reset()
    second = InMemorySpanExporter()
    telemetry.configure(exporter=second)
    with agent.override(model=TestModel(call_tools=[], custom_output_text="hi")):
        await _drain(_request())
    telemetry.configure().force_flush()  # type: ignore[union-attr]
    assert not first.get_finished_spans()
    assert any(s.name == telemetry.TURN_SPAN_NAME for s in second.get_finished_spans())
