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
from opentelemetry.trace import Span, StatusCode
from pydantic import ValidationError
from pydantic_ai import Agent, AgentRun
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
from pydantic_ai.usage import RunUsage, UsageLimits

from agent import telemetry
from agent.context import TREE, ContextError
from agent.deps import TurnDeps
from agent.executor import Executor, LocalExecutor
from agent.llm import build_model
from agent.schemas import (
    HistoryEntry,
    RecordedEntry,
    SubagentBlock,
    TextEntry,
    TurnRequest,
)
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
    "attach_figure": ("figure", "figure_id"),
    "render_plot": ("plot", "kind"),
    "create_figure": ("custom-figure", "figure_id"),
    "regenerate_figure": ("custom-figure", "figure_id"),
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
        knowledge=request.knowledge,
        monitors=request.monitors,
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


async def _stream_nodes(run: AgentRun[Any, Any]) -> AsyncIterator[TurnEvent]:
    """Iterate one bound agent run's nodes, yielding its text and tool events.

    Split out of `turn_events` so a `UsageLimitExceeded` raised mid-iteration
    can be caught around just this call, leaving `run` itself still bound
    (its `async with` block never unwound) for the history and usage read
    that follows either way.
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
                        ):
                            yield (ref[0], result.content)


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
                budget_exceeded = False
                async with agent.iter(
                    request.prompt,
                    deps=deps,
                    model=model,
                    message_history=history,
                    usage_limits=UsageLimits(tool_calls_limit=TOOL_CALL_BUDGET),
                ) as run:
                    try:
                        async for event in _stream_nodes(run):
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
                yield ("error", {"kind": "provider", "message": str(e)[:500]})
            yield ("done", {})
