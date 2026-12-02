"""Translate one PydanticAI run into sink signals."""

import asyncio
import dataclasses
import logging
from collections.abc import AsyncGenerator
from typing import Any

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

from pypsa_app.backend.agent import model, telemetry
from pypsa_app.backend.agent.deps import Exec, TurnDeps
from pypsa_app.backend.agent.events import (
    StreamEnd,
    TreeBudgetExceeded,
    stream_nodes,
    usage_event,
)
from pypsa_app.backend.agent.primary import TOOL_CALL_BUDGET, agent
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.schemas.agent import MessageFailure
from pypsa_app.backend.schemas.questions import AskPart
from pypsa_app.backend.schemas.turn import (
    HistoryEntry,
    RecordedEntry,
    TextEntry,
)
from pypsa_app.backend.services.agent.turn_input import TurnInput
from pypsa_app.backend.services.agent.turn_sink import (
    Failed,
    History,
    NewPart,
    TurnSignal,
)
from runner.calls.runtime import CallSurface

logger = logging.getLogger(__name__)


RATE_LIMITED = "The assistant is temporarily rate-limited. Please try again later."
GENERIC_FAILURE = "The assistant ran into an error. Please try again."
MESSAGE_CAP = 500
HTTP_TOO_MANY_REQUESTS = 429


def failure_message(e: Exception) -> str:
    """The user-facing sentence for a failed turn, built where the cause is known."""
    logger.error("Turn failed", exc_info=e)
    if not isinstance(e, ModelHTTPError):
        return GENERIC_FAILURE
    if e.status_code == HTTP_TOO_MANY_REQUESTS:
        return RATE_LIMITED
    if isinstance(e.body, dict):
        err = e.body.get("error")
        found = _text(
            err.get("message") if isinstance(err, dict) else e.body.get("message")
        )
        # Some providers put a generic sentence in `message` and the reason in
        # `detail` (issue 695): show both.
        detail = _text(err.get("detail")) if isinstance(err, dict) else ""
        if detail and detail not in found:
            found = f"{found}: {detail}" if found else detail
        if found:
            return found[:MESSAGE_CAP]
    return f"The model provider refused the request (HTTP {e.status_code})."


def _text(value: object) -> str:
    """`value` stripped when it is a string, else empty."""
    return value.strip() if isinstance(value, str) else ""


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


def strip_instructions(messages: list[ModelMessage]) -> list[ModelMessage]:
    """The messages with every request's `instructions` cleared."""
    return [
        dataclasses.replace(message, instructions=None)
        if isinstance(message, ModelRequest)
        else message
        for message in messages
    ]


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
    turn: TurnInput,
    exec: CallSurface | None,  # noqa: A002 the runner kwarg, a call surface
) -> TurnDeps:
    """The `TurnDeps` a turn runs with."""
    skills = _loaded_skills(turn)
    return TurnDeps(
        user_id=turn.user_id,
        project_id=turn.project_id,
        session_id=turn.session_id,
        message_id=turn.message_id,
        project=turn.project,
        model=turn.model,
        exec=(
            Exec(config=turn.exec, executor=exec.executor, envs=exec.envs)
            if turn.exec is not None and exec is not None
            else None
        ),
        skills=skills,
        knowledge=turn.knowledge,
        policy=turn.policy,
        monitors=turn.monitors,
        backends=turn.backends,
        local_mode=turn.local_mode,
        focused_report_id=turn.view.focused_report_id,
        view_line=turn.view.line,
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


async def turn_events(turn: TurnInput, deps: TurnDeps) -> AsyncGenerator[TurnSignal]:
    """Run one turn, yielding sink signals."""
    telemetry.configure()
    with telemetry.turn_span(
        str(turn.session_id), str(turn.message_id), turn.user_id, turn.project_id
    ) as span:
        try:
            built = model.build_model(turn.model)
            history = to_history(turn.history)
            budget_message: str | None = None
            async with agent.iter(
                turn.prompt,
                deps=deps,
                model=built,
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
            result = run.result
            if (
                budget_message is None
                and result is not None
                and isinstance(result.output, AskPart)
            ):
                yield NewPart(result.output)
            # build_history never replays an error row's blob.
            # Stored history drops instructions, pydantic-ai sends the current ones.
            yield History(
                ModelMessagesTypeAdapter.dump_python(
                    strip_instructions(run.new_messages()), mode="json"
                )
            )
            yield usage_event(usage)
            if budget_message is not None:
                yield Failed(MessageFailure(kind="budget", message=budget_message))
        except _StreamClosed:
            return
        except Exception as e:  # noqa: BLE001 failure_message logs it, the turn reports it
            telemetry.record_error(span, e)
            yield Failed(
                MessageFailure(
                    kind="provider",
                    message=failure_message(e),
                    status=e.status_code if isinstance(e, ModelHTTPError) else None,
                )
            )
