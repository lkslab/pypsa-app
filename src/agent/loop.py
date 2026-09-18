"""Translate one PydanticAI run into the turn event protocol.

`turn_events` yields `(event, data)` pairs so an in-process caller (local mode)
can consume them as they are produced; `turn_sse` frames the same stream as SSE
for the HTTP service. An ASGI-transport hop would buffer the whole body, so the
in-process path must never go through the HTTP app.
"""

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx
from opentelemetry.trace import StatusCode
from pydantic_ai import Agent
from pydantic_ai.exceptions import UsageLimitExceeded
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
from pydantic_ai.usage import UsageLimits

from agent import telemetry
from agent.deps import TurnDeps
from agent.executor import Executor, LocalExecutor
from agent.llm import build_model
from agent.schemas import HistoryEntry, RecordedEntry, TextEntry, TurnRequest
from agent.tools import TOOL_CALL_BUDGET, agent

logger = logging.getLogger(__name__)

# Tool name -> (SSE event name, the result-dict key that must be present to
# fire it, an optional gate key that must also be truthy). The whole tool
# result dict rides as the event's data either way, so the model still sees
# every field regardless of whether the gate suppresses the chip.
_REF_EVENTS: dict[str, tuple[str, str, str | None]] = {
    "save_report": ("report-created", "report_id", None),
    "snakemake": ("run-created", "run_id", None),
    "run_config": ("run-created", "run_id", None),
    # A reused baseline still returns run_id, but only a freshly dispatched
    # one should surface a new run chip.
    "ensure_baseline": ("run-created", "run_id", "created"),
    "attach_figure": ("figure", "figure_id", None),
    "submit_bundle": ("run-created", "run_id", None),
}


type TurnEvent = tuple[str, dict[str, Any]]


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def turn_sse(
    request: TurnRequest, *, executor: Executor | None = None
) -> AsyncIterator[str]:
    """`turn_events`, framed as SSE for the HTTP service."""
    async for event, data in turn_events(request, executor=executor):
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


def _summarize(content: object) -> str:
    text = json.dumps(content, default=str) if not isinstance(content, str) else content
    return text[:200]


async def turn_events(
    request: TurnRequest, *, executor: Executor | None = None
) -> AsyncIterator[TurnEvent]:
    """Run one turn and yield `(event, data)` pairs, ending with exactly one `done`.

    Building the model from the per-turn config runs inside the try along with the
    run itself, so a bad config (e.g. no API key) becomes an `error` event instead of
    an unhandled exception on the stream. `executor` is the seam the HTTP service
    injects a runtime-built executor through; local mode leaves it unset, which
    defaults to the in-process `LocalExecutor`.
    """
    telemetry.configure()
    with telemetry.turn_span(request.session_id, request.message_id) as span:
        async with httpx.AsyncClient(timeout=30.0) as http:
            deps = TurnDeps(
                app_base_url=request.app.base_url.rstrip("/"),
                turn_token=request.app.turn_token,
                http=http,
                exec_config=request.exec,
                project=request.project,
                instructions=request.instructions,
                active_skill=request.active_skill,
                knowledge=request.knowledge,
                monitors=request.monitors,
                executor=executor or LocalExecutor(),
            )
            try:
                model = build_model(request.model)
                deps.model = model
                history = _to_history(request.history)
                async with agent.iter(
                    request.prompt,
                    deps=deps,
                    model=model,
                    message_history=history,
                    usage_limits=UsageLimits(tool_calls_limit=TOOL_CALL_BUDGET),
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
                                async for event in stream:
                                    if isinstance(event, FunctionToolCallEvent):
                                        yield (
                                            "tool-call",
                                            {
                                                "id": event.part.tool_call_id,
                                                "name": event.part.tool_name,
                                                "args": event.part.args_as_dict(),
                                            },
                                        )
                                    elif isinstance(event, FunctionToolResultEvent):
                                        result = event.part
                                        yield (
                                            "tool-result",
                                            {
                                                "id": result.tool_call_id,
                                                "name": result.tool_name,
                                                "summary": _summarize(result.content),
                                            },
                                        )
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
            except UsageLimitExceeded:
                logger.warning(
                    "Turn hit the tool-call budget", extra={"limit": TOOL_CALL_BUDGET}
                )
                yield (
                    "error",
                    {
                        "kind": "budget",
                        "message": (
                            f"Tool-call budget of {TOOL_CALL_BUDGET} exhausted "
                            "for this turn"
                        ),
                    },
                )
            except Exception as e:
                logger.exception("Turn failed")
                span.record_exception(e)
                span.set_status(StatusCode.ERROR)
                yield ("error", {"kind": "provider", "message": str(e)[:500]})
            yield ("done", {})
