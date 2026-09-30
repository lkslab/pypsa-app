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
from pydantic_ai import AgentRun
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError, UsageLimitExceeded
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)
from pydantic_ai.usage import UsageLimits

from agent import telemetry
from agent.context import TREE, ContextError
from agent.deps import TurnDeps
from agent.events import (
    StreamEnd,
    TreeBudgetExceeded,
    TurnEvent,
    stream_nodes,
    usage_event,
)
from agent.executor import Executor, LocalExecutor
from agent.llm import build_model
from agent.schemas import (
    HistoryEntry,
    RecordedEntry,
    TextEntry,
    TurnRequest,
)
from agent.skillset import SKILL_NAMES
from agent.tools import TOOL_CALL_BUDGET, agent

logger = logging.getLogger(__name__)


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
    """The `TurnDeps` a turn runs with."""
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
        executor=executor or LocalExecutor(),
    )


class _StreamClosed(Exception):  # noqa: N818 internal control flow, not an error
    """The consumer closed the turn stream."""


async def _pump(run: AgentRun[Any, Any], deps: TurnDeps) -> None:
    """Feed the run's events onto the turn queue, then the end sentinel."""
    try:
        async for event in stream_nodes(run, budget=deps.budget):
            await deps.events.put(event)
    finally:
        await deps.events.put(StreamEnd.END)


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
            deps = _turn_deps(request, http, executor)
            try:
                model = build_model(request.model)
                deps.model = model
                history = _to_history(request.history)
                deps.history_len = len(history)
                budget_message: str | None = None
                async with agent.iter(
                    request.prompt,
                    deps=deps,
                    model=model,
                    message_history=history,
                    usage_limits=UsageLimits(
                        tool_calls_limit=TOOL_CALL_BUDGET,
                        # the tree budget is the only request cap across delegations
                        request_limit=None,
                    ),
                ) as run:
                    pump = asyncio.create_task(_pump(run, deps))
                    try:
                        while (item := await deps.events.get()) is not StreamEnd.END:
                            yield item
                        await pump
                    except GeneratorExit:
                        # pydantic-ai's `iter` awaits its run task while
                        # unwinding, which a GeneratorExit cannot do; leave
                        # the block through an ordinary exception instead.
                        raise _StreamClosed from None
                    except UsageLimitExceeded as exc:
                        budget_message = (
                            str(exc)
                            if isinstance(exc, TreeBudgetExceeded)
                            else (
                                f"Tool-call budget of {TOOL_CALL_BUDGET} "
                                "exhausted for this turn"
                            )
                        )
                        logger.warning(
                            "Turn hit a request budget",
                            extra={
                                "message_id": request.message_id,
                                "budget": budget_message,
                            },
                        )
                    finally:
                        # Closing the stream cancels the run and its tool tasks.
                        pump.cancel()
                        await asyncio.gather(pump, return_exceptions=True)
                usage = run.usage
                # Persisted even on the error-status row a budget exceedance
                # produces: build_history only replays a complete assistant
                # row's blob, so the mid-tool-call one here is never replayed.
                yield ("history", {"messages": json.loads(run.new_messages_json())})
                yield usage_event(usage)
                if budget_message is not None:
                    yield (
                        "error",
                        {
                            "kind": "budget",
                            "message": budget_message,
                        },
                    )
            except _StreamClosed:
                return
            except Exception as e:
                logger.exception("Turn failed")
                span.record_exception(e)
                span.set_status(StatusCode.ERROR)
                yield ("error", {"kind": "provider", "message": error_text(e)})
            yield ("done", {})
