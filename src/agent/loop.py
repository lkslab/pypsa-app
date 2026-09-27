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
from opentelemetry.trace import Span, StatusCode
from pydantic import ValidationError
from pydantic_ai import Agent, AgentRun
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError, UsageLimitExceeded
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
from pydantic_ai.usage import RunUsage, UsageLimits

from agent import telemetry
from agent.context import TREE, ContextError
from agent.deps import TurnDeps
from agent.events import TurnEvent, tool_call_data, tool_result_data
from agent.executor import Executor, LocalExecutor
from agent.llm import build_model
from agent.schemas import (
    HistoryEntry,
    RecordedEntry,
    SubagentBlock,
    TextEntry,
    TurnRequest,
)
from agent.skillset import SKILL_NAMES
from agent.subagent_tools import build_agent
from agent.subagents import (
    DEPTH_CAP,
    SubagentConfig,
    SubagentDeps,
    SubagentEnvelope,
    get_config,
    render_prompt,
)
from agent.tools import TOOL_CALL_BUDGET, agent

logger = logging.getLogger(__name__)

# Tool name -> (SSE event name, the result-dict key that must be present to
# fire it). The whole tool result dict rides as the event's data either way,
# so the model still sees every field regardless of whether the chip fires.
_REF_EVENTS: dict[str, tuple[str, str]] = {
    "add_finding": ("findings-updated", "report_id"),
    "replace_finding": ("findings-updated", "report_id"),
    "remove_finding": ("findings-updated", "report_id"),
    "attach_figure": ("figure", "figure_id"),
    "show_assumptions": ("figure", "figure_id"),
    "render_plot": ("plot", "kind"),
    "create_figure": ("custom-figure", "figure_id"),
    "regenerate_figure": ("custom-figure", "figure_id"),
    "show_toy_figure": ("custom-figure", "figure_id"),
    "run_toy_script": ("custom-figure", "figure_id"),
}


def _ref_events(
    tool_name: str | None, content: Any
) -> list[tuple[str, dict[str, Any]]]:
    """The chip events one tool result fires, per `_REF_EVENTS`."""
    ref = _REF_EVENTS.get(tool_name) if tool_name is not None else None
    if ref is None or not isinstance(content, dict) or ref[1] not in content:
        return []
    return [(ref[0], content)]


__all__ = ["TurnEvent", "turn_events", "turn_sse"]


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def error_text(exc: Exception) -> str:
    """One readable line for a failed turn, never a serialized provider dump.

    A provider's HTTP refusal names the model, the status and the reason the
    provider gave, dug out of whatever nesting a proxy wraps it in (the codex
    proxy carries the upstream's JSON as a string under `detail`).
    """
    if isinstance(exc, ModelHTTPError):
        head = f"The provider returned {exc.status_code} for {exc.model_name}"
        reason = _body_reason(exc.body)
        return (f"{head}: {reason}" if reason else head)[:500]
    if isinstance(exc, ModelAPIError):
        return f"{exc.model_name}: {exc.message}"[:500]
    return f"{type(exc).__name__}: {exc}"[:500]


def _body_reason(body: object) -> str | None:
    """The innermost human-readable reason in an error body, or None."""
    if isinstance(body, str):
        text = body.strip()
        try:
            parsed = json.loads(text)
        except ValueError:
            return text or None
        return _body_reason(parsed) or text or None
    if isinstance(body, dict):
        for key in ("error", "detail", "message"):
            reason = _body_reason(body.get(key))
            if reason:
                return reason
    return None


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


def _resolve_active_agent(request: TurnRequest) -> str | None:
    """`request.active_agent`, degraded to the default (`None`) when stale.

    `tools.py` resolves the active agent through `TREE.primary` on every tool
    visibility check and instructions build, which raises `ContextError` for a
    name the tree no longer carries. Left unchecked, a session pinned to an
    agent removed from a later context tree would only surface that as a
    misleading provider error mid-composition. Checked once here instead, so
    the turn falls back to the default agent and `TREE.primary` keeps raising
    for every other caller.
    """
    if request.active_agent is None:
        return None
    try:
        TREE.primary(request.active_agent)
    except ContextError:
        logger.warning(
            "Unknown active agent, falling back to the default",
            extra={
                "session_id": request.session_id,
                "active_agent": request.active_agent,
            },
        )
        return None
    return request.active_agent


def _turn_deps(
    request: TurnRequest, http: httpx.AsyncClient, executor: Executor | None
) -> TurnDeps:
    """The `TurnDeps` the consultant and subagent branches both build.

    Shared so a new `TurnDeps` field only needs adding here, instead of in
    both `turn_events` and `_run_subagent`.
    """
    return TurnDeps(
        app_base_url=request.app.base_url.rstrip("/"),
        turn_token=request.app.turn_token,
        http=http,
        exec_config=request.exec,
        project=request.project,
        instructions=request.instructions,
        active_agent=_resolve_active_agent(request),
        study_type=request.study_type,
        skills=frozenset(request.skills) & SKILL_NAMES,
        knowledge=request.knowledge,
        monitors=request.monitors,
        events=asyncio.Queue(),
        executor=executor or LocalExecutor(),
    )


def _usage_event(usage: RunUsage) -> TurnEvent:
    """The `usage` event both branches yield once their run ends."""
    return (
        "usage",
        {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_read_tokens": usage.cache_read_tokens,
            "cache_write_tokens": usage.cache_write_tokens,
        },
    )


async def _stream_nodes(
    run: AgentRun[Any, Any], events: asyncio.Queue[TurnEvent] | None = None
) -> AsyncIterator[TurnEvent]:
    """Iterate one bound agent run's nodes, yielding its text and tool events.

    Split out of `turn_events` so a `UsageLimitExceeded` raised mid-iteration
    can be caught around just this call, leaving `run` itself still bound
    (its `async with` block never unwound) for the history and usage read
    that follows either way. `events` is the turn's queue a nested agent
    forwards its calls into (`_merge`); a subagent's own run has none.
    """
    async for node in run:
        if Agent.is_model_request_node(node):
            async with node.stream(run.ctx) as stream:
                async for event in stream:
                    if (
                        isinstance(event, PartStartEvent)
                        and isinstance(event.part, TextPart)
                        and event.part.content
                    ):
                        yield ("text-delta", {"delta": event.part.content})
                    elif isinstance(event, PartDeltaEvent) and isinstance(
                        event.delta, TextPartDelta
                    ):
                        yield ("text-delta", {"delta": event.delta.content_delta})
        elif Agent.is_call_tools_node(node):
            async with node.stream(run.ctx) as stream:
                merged = _merge(stream, events) if events is not None else stream
                async for item in merged:
                    if isinstance(item, tuple):
                        # A nested agent's call, already tagged; never a chip,
                        # the outer result fires it.
                        yield item
                        continue
                    event = item
                    if isinstance(event, FunctionToolCallEvent):
                        yield ("tool-call", tool_call_data(event.part))
                    elif isinstance(event, FunctionToolResultEvent):
                        result = event.part
                        yield ("tool-result", tool_result_data(result))
                        for chip in _ref_events(result.tool_name, result.content):
                            yield chip


async def _run_subagent(
    request: TurnRequest,
    block: SubagentBlock,
    config: SubagentConfig[Any],
    state: Any,
    span: Span,
    *,
    executor: Executor | None,
) -> AsyncIterator[TurnEvent]:
    """Run a validated subagent call, ending with the envelope and `done`.

    Emits history and usage before any error, mirroring the consultant
    branch of `turn_events`. The one extra step is the envelope itself,
    always emitted right after `usage` and before any paired `error` event.
    """
    async with httpx.AsyncClient(timeout=30.0) as http:
        turn = _turn_deps(request, http, executor)
        try:
            model = build_model(request.model)
            turn.model = model
            history = _to_history(request.history)
            deps = SubagentDeps(
                turn=turn, name=block.name, call_id=block.call_id, state=state
            )
            budget_exceeded = False
            async with build_agent(config).iter(
                request.prompt if request.prompt else render_prompt(state),
                deps=deps,
                model=model,
                message_history=history,
                usage_limits=UsageLimits(request_limit=config.request_limit),
            ) as run:
                try:
                    async for event in _stream_nodes(run):
                        yield event
                except UsageLimitExceeded:
                    budget_exceeded = True
                    logger.warning(
                        "Subagent hit its request budget",
                        extra={"subagent": config.name, "limit": config.request_limit},
                    )
            usage = run.usage
            yield ("history", {"messages": json.loads(run.new_messages_json())})
            yield _usage_event(usage)
            counts = {
                "requests": usage.requests,
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
            }
            result = run.result
            if budget_exceeded:
                message = f"request budget of {config.request_limit} exhausted"
                envelope = SubagentEnvelope(error=message, **counts)
                yield ("output", envelope.model_dump(mode="json"))
                yield ("error", {"kind": "budget", "message": message})
            elif result is None:
                message = "the subagent run ended without an output"
                envelope = SubagentEnvelope(error=message, **counts)
                yield ("output", envelope.model_dump(mode="json"))
                yield ("error", {"kind": "subagent", "message": message})
            else:
                output = result.output
                envelope = SubagentEnvelope(
                    output=output if isinstance(output, str) else output.model_dump(),
                    **counts,
                )
                yield ("output", envelope.model_dump(mode="json"))
        except Exception as e:
            logger.exception("Subagent run failed", extra={"subagent": config.name})
            span.record_exception(e)
            span.set_status(StatusCode.ERROR)
            message = str(e)[:500]
            yield ("output", SubagentEnvelope(error=message).model_dump(mode="json"))
            yield ("error", {"kind": "subagent", "message": message})
        yield ("done", {})


def _validation_message(e: ValidationError) -> str:
    """A compact, complete field-by-field refusal for a subagent input.

    `str(e)` carries pydantic's own `input_value=...` dump, `[type=missing,
    ...]` markers and an `errors.pydantic.dev` URL per error, none of it
    meant for a model to read; this renders just the field path and message.
    """
    return "; ".join(
        f"{'.'.join(str(loc) for loc in err['loc'])}: {err['msg']}"
        for err in e.errors()
    )


async def _subagent_turn_events(
    request: TurnRequest,
    block: SubagentBlock,
    span: Span,
    *,
    executor: Executor | None,
) -> AsyncIterator[TurnEvent]:
    """The subagent branch of `turn_events`.

    Refuses before any run for an unknown name, an over-cap depth, or input
    that fails validation, emitting just the envelope, `error`, and `done`
    with no `TurnDeps` or HTTP client. Anything past that hands off to
    `_run_subagent`.
    """
    config = get_config(block.name)
    if config is None:
        message = f"unknown subagent '{block.name}'"
    elif block.depth > DEPTH_CAP:
        message = f"subagent depth cap of {DEPTH_CAP} exceeded"
    else:
        try:
            state = config.input_model.model_validate(block.input)
        except ValidationError as e:
            message = _validation_message(e)
        else:
            async for event in _run_subagent(
                request, block, config, state, span, executor=executor
            ):
                yield event
            return
    yield ("output", SubagentEnvelope(error=message).model_dump(mode="json"))
    yield ("error", {"kind": "subagent", "message": message})
    yield ("done", {})


async def turn_events(
    request: TurnRequest, *, executor: Executor | None = None
) -> AsyncIterator[TurnEvent]:
    """Run one turn and yield `(event, data)` pairs, ending with exactly one `done`.

    Building the model from the per-turn config runs inside the try along with the
    run itself, so a bad config (e.g. no API key) becomes an `error` event instead of
    an unhandled exception on the stream. `executor` is the seam the HTTP service
    injects a runtime-built executor through; local mode leaves it unset, which
    defaults to the in-process `LocalExecutor`. A `request.subagent` block
    replays that dispatch as a turn of its own instead of the consultant's.
    """
    telemetry.configure()
    if request.subagent is not None:
        block = request.subagent
        with telemetry.turn_span(
            request.session_id,
            request.message_id,
            subagent_name=block.name,
            call_id=block.call_id,
        ) as span:
            async for event in _subagent_turn_events(
                request, block, span, executor=executor
            ):
                yield event
        return
    with telemetry.turn_span(request.session_id, request.message_id) as span:
        async with httpx.AsyncClient(timeout=30.0) as http:
            deps = _turn_deps(request, http, executor)
            try:
                model = build_model(request.model)
                deps.model = model
                history = _to_history(request.history)
                deps.history_len = len(history)
                budget_exceeded = False
                async with agent.iter(
                    request.prompt,
                    deps=deps,
                    model=model,
                    message_history=history,
                    usage_limits=UsageLimits(tool_calls_limit=TOOL_CALL_BUDGET),
                ) as run:
                    try:
                        async for event in _stream_nodes(run, deps.events):
                            yield event
                    except UsageLimitExceeded:
                        budget_exceeded = True
                        logger.warning(
                            "Turn hit the tool-call budget",
                            extra={"limit": TOOL_CALL_BUDGET},
                        )
                usage = run.usage
                # Persisted even on the error-status row a budget exceedance
                # produces: build_history only replays a complete assistant
                # row's blob, so the mid-tool-call one here is never replayed.
                yield ("history", {"messages": json.loads(run.new_messages_json())})
                yield _usage_event(usage)
                if budget_exceeded:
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
                yield ("error", {"kind": "provider", "message": error_text(e)})
            yield ("done", {})
