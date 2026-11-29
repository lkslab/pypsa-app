"""Build real OTLP/HTTP trace payloads for receiver tests.

Runs an actual ``pydantic_ai.Agent`` on a ``FunctionModel`` under a fresh
``TracerProvider``, so the spans exercised here are the same shape the real
app emits: one ``turn`` span (the receiver's ingest contract in ``store.py``)
wrapping the pydantic-ai instrumentation spans for one tool-calling round trip.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai import Agent
from pydantic_ai.agent import InstrumentationSettings
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from testbench.store import ATTR_MESSAGE_ID, ATTR_SESSION_ID, TURN_SPAN_NAME

if TYPE_CHECKING:
    from collections.abc import Callable

    from opentelemetry.sdk.trace import ReadableSpan
    from pydantic_ai.messages import ModelMessage

_TRACER_NAME = "pypsa_app.agent"


def _model_fn(
    tool_name: str, reply: str
) -> Callable[[list[ModelMessage], AgentInfo], ModelResponse]:
    """A `FunctionModel` function named `fn`: one tool call, then a text reply."""

    def fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        last = messages[-1]
        if any(isinstance(part, ToolReturnPart) for part in last.parts):
            return ModelResponse(parts=[TextPart(reply)])
        return ModelResponse(
            parts=[ToolCallPart(tool_name=tool_name, args={"a": 1, "b": 2})]
        )

    return fn


async def _run_turn(
    session_id: str,
    message_id: str,
    *,
    instructions: str,
    tool_name: str,
    prompt: str,
    reply: str,
    extra_attributes: dict[str, str] | None = None,
) -> list[ReadableSpan]:
    """Run one instrumented agent turn, returning its finished spans in export order."""
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    Agent.instrument_all(InstrumentationSettings(tracer_provider=provider))
    try:
        agent: Agent[None, str] = Agent(
            FunctionModel(_model_fn(tool_name, reply)),
            name="agent",
            instructions=instructions,
        )

        @agent.tool_plain(name=tool_name)
        def _tool(a: int, b: int) -> int:
            return a + b

        tracer = provider.get_tracer(_TRACER_NAME)
        with tracer.start_as_current_span(
            TURN_SPAN_NAME,
            attributes={
                ATTR_SESSION_ID: session_id,
                ATTR_MESSAGE_ID: message_id,
                **(extra_attributes or {}),
            },
        ):
            await agent.run(prompt)
    finally:
        Agent.instrument_all(False)  # noqa: FBT003 - pydantic-ai's own positional bool arg

    return exporter.get_finished_spans()


async def turn_payload(
    session_id: str,
    message_id: str,
    *,
    instructions: str = "Be terse.",
    tool_name: str = "add",
    prompt: str = "add 1 and 2",
    reply: str = "three",
    extra_attributes: dict[str, str] | None = None,
) -> bytes:
    """One turn's spans, encoded as a single OTLP/HTTP protobuf export body."""
    spans = await _run_turn(
        session_id,
        message_id,
        instructions=instructions,
        tool_name=tool_name,
        prompt=prompt,
        reply=reply,
        extra_attributes=extra_attributes,
    )
    return encode_spans(spans).SerializeToString()


async def turn_payload_split(
    session_id: str,
    message_id: str,
    *,
    instructions: str = "Be terse.",
    tool_name: str = "add",
    prompt: str = "add 1 and 2",
    reply: str = "three",
) -> tuple[bytes, bytes]:
    """The same turn's spans as two export bodies: children first, `turn` alone second.

    The order a `BatchSpanProcessor` actually exports in, since the `turn`
    span (the outermost one) always ends, and so gets queued for export,
    last.
    """
    spans = await _run_turn(
        session_id,
        message_id,
        instructions=instructions,
        tool_name=tool_name,
        prompt=prompt,
        reply=reply,
    )
    children = [span for span in spans if span.name != TURN_SPAN_NAME]
    turn = [span for span in spans if span.name == TURN_SPAN_NAME]
    return (
        encode_spans(children).SerializeToString(),
        encode_spans(turn).SerializeToString(),
    )
