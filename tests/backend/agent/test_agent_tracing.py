"""Turn tracing: one `turn` span per reply, gated on the OTLP endpoint env var.

Driven at the turn-loop seam with an in-memory exporter. `Agent.instrument_all` is
process-global, so the autouse fixture resets it and the telemetry singleton around
every test.
"""

import uuid
from collections.abc import AsyncIterator, Iterator

import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode, get_current_span
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pypsa_app.backend.agent import telemetry
from pypsa_app.backend.schemas.turn import ModelConfig
from pypsa_app.backend.services.agent.turn_input import TurnInput
from pypsa_app.backend.services.agent.turn_sink import Failed, Usage
from tests.support.agent import collect_events, make_turn
from tests.support.agent_llm import patch_build_model


@pytest.fixture(autouse=True)
def _reset_telemetry() -> Iterator[None]:
    """Instrumentation and the singleton are process-global: reset both."""
    telemetry.reset()
    yield
    telemetry.reset()


SESSION_ID = uuid.uuid4()
MESSAGE_ID = uuid.uuid4()


def _request(prompt: str = "list my networks") -> TurnInput:
    return make_turn(
        session_id=SESSION_ID,
        message_id=MESSAGE_ID,
        prompt=prompt,
        model=ModelConfig(
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com/v1/",
        ),
    )


async def _drain(request: TurnInput) -> list[tuple[str, dict]]:
    return await collect_events(request)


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


def _text_reply(messages: list, info: AgentInfo) -> ModelResponse:
    return ModelResponse(parts=[TextPart("hi")])


async def _text_stream(messages: list, info: AgentInfo):
    yield "hi"


async def test_configured_turn_emits_one_turn_span_with_correlation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = InMemorySpanExporter()
    telemetry.configure(exporter=exporter)
    patch_build_model(
        monkeypatch, FunctionModel(_text_reply, stream_function=_text_stream)
    )
    await _drain(_request())
    spans = _finished(exporter)
    turns = [s for s in spans if s.name == telemetry.TURN_SPAN_NAME]
    assert len(turns) == 1
    turn = turns[0]
    assert turn.attributes[telemetry.ATTR_SESSION_ID] == str(SESSION_ID)
    assert turn.attributes[telemetry.ATTR_MESSAGE_ID] == str(MESSAGE_ID)


async def test_pydantic_ai_spans_nest_under_the_turn_span(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = InMemorySpanExporter()
    telemetry.configure(exporter=exporter)
    patch_build_model(
        monkeypatch, FunctionModel(_text_reply, stream_function=_text_stream)
    )
    await _drain(_request())
    spans = _finished(exporter)
    turn = _by_name(spans, telemetry.TURN_SPAN_NAME)
    others = [s for s in spans if s.context.span_id != turn.context.span_id]
    assert others
    assert all(_has_ancestor(s, turn, spans) for s in others)
    names = {s.name for s in spans}
    assert "invoke_agent agent" in names
    assert any(n.startswith("chat ") for n in names)


async def test_chat_span_carries_content_and_request_parameters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = InMemorySpanExporter()
    telemetry.configure(exporter=exporter)
    patch_build_model(
        monkeypatch, FunctionModel(_text_reply, stream_function=_text_stream)
    )
    await _drain(_request())
    spans = _finished(exporter)
    chat = next(s for s in spans if s.name.startswith("chat "))
    assert "gen_ai.system_instructions" in chat.attributes
    assert "gen_ai.tool.definitions" in chat.attributes


async def test_model_runs_inside_a_recording_span_sharing_the_turn_trace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = InMemorySpanExporter()
    telemetry.configure(exporter=exporter)
    captured: dict = {}

    async def capturing(messages, info: AgentInfo) -> AsyncIterator[str]:
        span = get_current_span()
        captured["recording"] = span.is_recording()
        captured["trace_id"] = span.get_span_context().trace_id
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=capturing))
    await _drain(_request())

    spans = _finished(exporter)
    turn = _by_name(spans, telemetry.TURN_SPAN_NAME)
    assert captured["recording"] is True
    assert captured["trace_id"] == turn.context.trace_id


async def test_raising_model_marks_turn_span_error_and_stream_still_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = InMemorySpanExporter()
    telemetry.configure(exporter=exporter)

    async def boom(messages, info: AgentInfo) -> AsyncIterator[str]:
        msg = "rate limited"
        raise RuntimeError(msg)
        yield ""  # pragma: no cover - keeps this an async generator

    patch_build_model(monkeypatch, FunctionModel(stream_function=boom))
    events = await _drain(_request())

    assert isinstance(events[-1], Failed)
    spans = _finished(exporter)
    turn = _by_name(spans, telemetry.TURN_SPAN_NAME)
    assert turn.status.status_code == StatusCode.ERROR


async def test_env_unset_configures_nothing_and_leaves_no_recording_span(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert telemetry.configure() is None
    captured: dict = {}

    async def capturing(messages, info: AgentInfo) -> AsyncIterator[str]:
        captured["recording"] = get_current_span().is_recording()
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=capturing))
    events = await _drain(_request())

    assert isinstance(events[-1], Usage)
    assert captured["recording"] is False


async def test_endpoint_set_decides_once_and_returns_the_same_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:4318")
    telemetry.reset()
    provider = telemetry.configure()
    assert provider is not None
    assert telemetry.configure() is provider


async def test_reset_then_reconfigure_routes_spans_to_the_new_exporter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = InMemorySpanExporter()
    telemetry.configure(exporter=first)
    telemetry.reset()
    second = InMemorySpanExporter()
    telemetry.configure(exporter=second)
    patch_build_model(
        monkeypatch, FunctionModel(_text_reply, stream_function=_text_stream)
    )
    await _drain(_request())
    telemetry.configure().force_flush()  # type: ignore[union-attr]
    assert not first.get_finished_spans()
    assert any(s.name == telemetry.TURN_SPAN_NAME for s in second.get_finished_spans())
