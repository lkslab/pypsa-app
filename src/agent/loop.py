"""Translate one PydanticAI run into the turn event protocol.

`turn_events` yields `(event, data)` pairs so an in-process caller (local mode)
can consume them as they are produced; `turn_sse` frames the same stream as SSE
for the HTTP service. An ASGI-transport hop would buffer the whole body, so the
in-process path must never go through the HTTP app.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx
from opentelemetry.trace import StatusCode
from pydantic_ai import Agent
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    UserPromptPart,
)

from agent import telemetry
from agent.deps import TurnDeps
from agent.events import TurnEvent, tool_call_data, tool_result_data
from agent.llm import build_model
from agent.schemas import HistoryEntry, RecordedEntry, TextEntry, TurnRequest
from agent.tools import agent

logger = logging.getLogger(__name__)

# Tool name -> (SSE event name, the result-dict key that must be present to
# fire it, an optional gate key that must also be truthy). The whole tool
# result dict rides as the event's data either way, so the model still sees
# every field regardless of whether the gate suppresses the chip.
_REF_EVENTS: dict[str, tuple[str, str, str | None]] = {
    "save_report": ("report-created", "report_id", None),
    # A reused baseline still returns run_id, but only a freshly dispatched
    # one should surface a new run chip.
    "ensure_baseline": ("run-created", "run_id", "created"),
    "attach_figure": ("figure", "figure_id", None),
    "plot": ("figure", "figure_id", None),
    "submit_bundle": ("run-created", "run_id", None),
}


__all__ = ["TurnEvent", "turn_events", "turn_sse"]


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def turn_sse(request: TurnRequest) -> AsyncIterator[str]:
    """`turn_events`, framed as SSE for the HTTP service."""
    async for event, data in turn_events(request):
        yield _sse(event, data)


def _to_history(entries: list[HistoryEntry]) -> list[ModelMessage]:
    history: list[ModelMessage] = []
    for entry in entries:
        if isinstance(entry, TextEntry):
            if entry.role == "user":
                history.append(
                    ModelRequest(parts=[UserPromptPart(content=entry.content)])
                )
            else:
                history.append(ModelResponse(parts=[TextPart(content=entry.content)]))
        elif isinstance(entry, RecordedEntry):
            history.extend(ModelMessagesTypeAdapter.validate_python(entry.messages))
    return history


async def _merge[T](
    stream: AsyncIterator[T], queue: asyncio.Queue[TurnEvent]
) -> AsyncIterator[T | TurnEvent]:
    """Yield the node stream's items and, as they arrive, the queue's events.

    A tool runs inside the stream's `__anext__`, so while it runs the stream
    is silent; a nested agent inside that tool pushes its own tool events
    into the queue instead. Racing the two lets those events out live. The
    queue is drained before every stream item, so a nested call always
    precedes its parent's `tool-result`, and once more when the stream ends.
    Only the queue task is ever cancelled: cancelling a pending `__anext__`
    would abort the tool it is running.
    """
    next_task = asyncio.ensure_future(anext(stream))
    get_task = asyncio.ensure_future(queue.get())
    try:
        while True:
            done, _ = await asyncio.wait(
                {next_task, get_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if get_task in done:
                yield get_task.result()
                get_task = asyncio.ensure_future(queue.get())
            if next_task in done:
                while not queue.empty():
                    yield queue.get_nowait()
                try:
                    item = next_task.result()
                except StopAsyncIteration:
                    return
                yield item
                next_task = asyncio.ensure_future(anext(stream))
    finally:
        get_task.cancel()


async def turn_events(request: TurnRequest) -> AsyncIterator[TurnEvent]:
    """Run one turn and yield `(event, data)` pairs, ending with exactly one `done`.

    Building the model from the per-turn config runs inside the try along with the
    run itself, so a bad config (e.g. no API key) becomes an `error` event instead of
    an unhandled exception on the stream.
    """
    telemetry.configure()
    with telemetry.turn_span(request.session_id, request.message_id) as span:
        async with httpx.AsyncClient(timeout=30.0) as http:
            events: asyncio.Queue[TurnEvent] = asyncio.Queue()
            deps = TurnDeps(
                app_base_url=request.app.base_url.rstrip("/"),
                turn_token=request.app.turn_token,
                http=http,
                exec_config=request.exec,
                project=request.project,
                instructions=request.instructions,
                knowledge=request.knowledge,
                events=events,
            )
            try:
                model = build_model(request.model)
                deps.model = model
                history = _to_history(request.history)
                async with agent.iter(
                    request.prompt, deps=deps, model=model, message_history=history
                ) as run:
                    async for node in run:
                        if Agent.is_model_request_node(node):
                            async with node.stream(run.ctx) as stream:
                                async for event in stream:
                                    if (
                                        isinstance(event, PartStartEvent)
                                        and isinstance(event.part, TextPart)
                                        and event.part.content
                                    ):
                                        yield (
                                            "text-delta",
                                            {"delta": event.part.content},
                                        )
                                    elif isinstance(
                                        event, PartDeltaEvent
                                    ) and isinstance(event.delta, TextPartDelta):
                                        yield (
                                            "text-delta",
                                            {"delta": event.delta.content_delta},
                                        )
                        elif Agent.is_call_tools_node(node):
                            async with node.stream(run.ctx) as stream:
                                async for item in _merge(stream, events):
                                    if isinstance(item, tuple):
                                        # A nested agent's call, already tagged;
                                        # never a chip, the outer result fires it.
                                        yield item
                                        continue
                                    event = item
                                    if isinstance(event, FunctionToolCallEvent):
                                        yield ("tool-call", tool_call_data(event.part))
                                    elif isinstance(event, FunctionToolResultEvent):
                                        result = event.part
                                        yield ("tool-result", tool_result_data(result))
                                        ref = (
                                            _REF_EVENTS.get(result.tool_name)
                                            if result.tool_name is not None
                                            else None
                                        )
                                        if (
                                            ref is not None
                                            and isinstance(result.content, dict)
                                            and ref[1] in result.content
                                            and (
                                                ref[2] is None
                                                or result.content.get(ref[2])
                                            )
                                        ):
                                            yield (ref[0], result.content)
                usage = run.usage
                yield ("history", {"messages": json.loads(run.new_messages_json())})
                yield (
                    "usage",
                    {
                        "input_tokens": usage.input_tokens,
                        "output_tokens": usage.output_tokens,
                        "cache_read_tokens": usage.cache_read_tokens,
                        "cache_write_tokens": usage.cache_write_tokens,
                    },
                )
            except Exception as e:
                logger.exception("Turn failed")
                span.record_exception(e)
                span.set_status(StatusCode.ERROR)
                yield ("error", {"kind": "provider", "message": str(e)[:500]})
            yield ("done", {})
