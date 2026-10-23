"""Translate one PydanticAI run into typed wire events and sink signals."""

import asyncio
import json
import logging
from collections.abc import AsyncGenerator
from typing import Any

from opentelemetry.trace import StatusCode
from pydantic_ai import AgentRun
from pydantic_ai.exceptions import ModelHTTPError, UsageLimitExceeded
from pydantic_ai.messages import (
    ModelMessage,
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    UserPromptPart,
)
from pydantic_ai.usage import UsageLimits

from pypsa_app.backend.agent import telemetry
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.events import (
    StreamEnd,
    TreeBudgetExceeded,
    TurnEvent,
    stream_nodes,
    usage_event,
)
from pypsa_app.backend.agent.llm import build_model
from pypsa_app.backend.agent.tools import TOOL_CALL_BUDGET, agent
from pypsa_app.backend.schemas.turn import (
    HistoryEntry,
    RecordedEntry,
    TextEntry,
    role_config,
)
from pypsa_app.backend.schemas.turn_events import FailureEvent
from pypsa_app.backend.services.agent.turn_input import TurnInput
from pypsa_app.backend.services.agent.turn_sink import History
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from runner.percall.executor import Executor

logger = logging.getLogger(__name__)


RATE_LIMITED = "The assistant is temporarily rate-limited. Please try again later."
GENERIC_FAILURE = "The assistant ran into an error. Please try again."
MESSAGE_CAP = 500
HTTP_TOO_MANY_REQUESTS = 429


def failure_message(e: Exception) -> str:
    """The user-facing line for a failed turn, built where the cause is known.

    A provider's HTTP refusal names the status, the model and the reason the
    provider gave, dug out of whatever nesting a proxy wraps it in (the codex
    proxy carries the upstream's JSON as a string under `detail`), never a
    serialized provider dump. Any other failure is the generic sentence.
    """
    logger.error("Turn failed", exc_info=e)
    if not isinstance(e, ModelHTTPError):
        return GENERIC_FAILURE
    if e.status_code == HTTP_TOO_MANY_REQUESTS:
        return RATE_LIMITED
    head = f"The provider returned {e.status_code} for {e.model_name}"
    reason = _body_reason(e.body)
    return (f"{head}: {reason}" if reason else head)[:MESSAGE_CAP]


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


def to_history(entries: list[HistoryEntry]) -> list[ModelMessage]:
    """The model messages a request's history entries replay as."""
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
        else:
            preamble = TREE.render("compacted-history", summary=entry.content)
            history.append(ModelRequest(parts=[UserPromptPart(content=preamble)]))
    return history


def _loaded_skills(turn: TurnInput) -> set[str]:
    """The turn's skills the tree still carries, warning on each dropped one."""
    skills = set()
    for name in turn.skills:
        if name in TREE.skill_names:
            skills.add(name)
            continue
        logger.warning(
            "Unknown skill, dropped",
            extra={"session_id": str(turn.session_id), "skill": name},
        )
    return skills


def turn_deps(
    turn: TurnInput, *, executor: Executor, registry: BackendRegistry
) -> TurnDeps:
    """The `TurnDeps` a turn runs with."""
    skills = _loaded_skills(turn)
    return TurnDeps(
        user_id=turn.user_id,
        project_id=turn.project_id,
        session_id=turn.session_id,
        message_id=turn.message_id,
        registry=registry,
        exec_config=turn.exec,
        project=turn.project,
        instructions=turn.instructions,
        study_type=turn.study_type,
        skills=skills,
        invoked_skills=frozenset(turn.invoked_skills) & skills,
        knowledge=turn.knowledge,
        monitors=turn.monitors,
        backends=turn.backends,
        local_mode=turn.local_mode,
        executor=executor,
        roles=turn.roles,
        figures_possible=turn.figures_possible,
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


async def turn_events(turn: TurnInput, deps: TurnDeps) -> AsyncGenerator[TurnEvent]:
    """Run one turn, yielding wire events and sink signals."""
    telemetry.configure()
    with telemetry.turn_span(str(turn.session_id), str(turn.message_id)) as span:
        try:
            model = build_model(role_config(turn.roles, "chat"))
            deps.model = model
            history = to_history(turn.history)
            budget_message: str | None = None
            async with agent.iter(
                turn.prompt,
                deps=deps,
                model=model,
                message_history=history,
                usage_limits=UsageLimits(
                    tool_calls_limit=TOOL_CALL_BUDGET,
                    # The tree budget is the only request cap across delegations.
                    request_limit=None,
                ),
            ) as run:
                pump = asyncio.create_task(_pump(run, deps))
                try:
                    while (item := await deps.events.get()) is not StreamEnd.END:
                        yield item
                    await pump
                except GeneratorExit:
                    # `iter` awaits while unwinding, which GeneratorExit cannot do.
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
                            "message_id": str(turn.message_id),
                            "budget": budget_message,
                        },
                    )
                finally:
                    # Closing the stream cancels the run and its tool tasks.
                    pump.cancel()
                    await asyncio.gather(pump, return_exceptions=True)
            usage = run.usage
            # build_history never replays an error row's blob.
            yield History(json.loads(run.new_messages_json()))
            yield usage_event(usage)
            if budget_message is not None:
                yield FailureEvent(kind="budget", message=budget_message)
        except _StreamClosed:
            return
        except Exception as e:  # noqa: BLE001 failure_message logs it, the turn reports it
            span.record_exception(e)
            span.set_status(StatusCode.ERROR)
            yield FailureEvent(
                kind="provider",
                message=failure_message(e),
                status=e.status_code if isinstance(e, ModelHTTPError) else None,
            )
