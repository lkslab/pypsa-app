"""The turn event union and the node streamer that produces it."""

import enum
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, get_args

from pydantic_ai import Agent, AgentRun
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    PartDeltaEvent,
    PartStartEvent,
    RetryPromptPart,
    TextPart,
    TextPartDelta,
    ToolReturnPart,
)
from pydantic_ai.messages import (
    ToolCallPart as ModelToolCallPart,
)
from pydantic_ai.usage import RunUsage

from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.effects import Effects
from pypsa_app.backend.schemas.agent import ToolCallPart
from pypsa_app.backend.services.agent.turn_sink import (
    NewPart,
    TextDelta,
    ToolResult,
    TurnSignal,
    Usage,
)

TREE_REQUEST_BUDGET = 80
MAX_CONCURRENT_DELEGATIONS = 4
SUMMARY_CAP = 200


@dataclass(frozen=True)
class Tag:
    """A delegated run's identity: its agent name and the parent's call id."""

    agent: str
    parent_id: str


class StreamEnd(enum.Enum):
    """The sentinel closing a turn's event queue."""

    END = enum.auto()


class TreeBudgetExceeded(UsageLimitExceeded):
    """The turn's run tree spent its whole model-request budget."""

    def __init__(self, limit: int) -> None:
        super().__init__(f"Request budget of {limit} exhausted for this turn")


@dataclass
class TreeBudget:
    """Model requests left for a turn's whole run tree, shared by every run."""

    limit: int = TREE_REQUEST_BUDGET
    spent: int = 0

    def spend(self) -> None:
        if self.spent >= self.limit:
            raise TreeBudgetExceeded(self.limit)
        self.spent += 1


def summarize(content: object) -> str:
    text = json.dumps(content, default=str) if not isinstance(content, str) else content
    return text[:SUMMARY_CAP]


def tool_call_part(part: ModelToolCallPart, tag: Tag | None = None) -> ToolCallPart:
    return ToolCallPart(
        type="tool-call",
        id=part.tool_call_id,
        name=part.tool_name,
        args=part.args_as_dict(),
        agent=tag.agent if tag else None,
        parent_id=tag.parent_id if tag else None,
    )


def tool_result(
    part: ToolReturnPart | RetryPromptPart, effects: Effects | None
) -> ToolResult:
    return ToolResult(
        part.tool_call_id,
        summarize(part.content),
        list(effects.touches) if effects else [],
    )


def _build_part(model: effects.Part, content: dict[str, Any]) -> NewPart | None:
    fields = {}
    for key, info in model.model_fields.items():
        if key == "type":
            continue
        if key in content:
            fields[key] = content[key]
        elif info.is_required():
            return None
    (kind,) = get_args(model.model_fields["type"].annotation)
    return NewPart(model.model_validate({"type": kind, **fields}))


def ref_parts(effects: Effects | None, content: object) -> list[NewPart]:
    """The parts a tool result adds to the message: one per `placed` item, else one."""
    if effects is None or effects.part is None or not isinstance(content, dict):
        return []
    placed = content.get("placed")
    items = placed if isinstance(placed, list) else [content]
    built = (_build_part(effects.part, item) for item in items)
    return [p for p in built if p is not None]


def usage_event(usage: RunUsage) -> Usage:
    """The `Usage` signal yielded once a run ends."""
    return Usage(
        usage.input_tokens,
        usage.output_tokens,
        usage.cache_read_tokens,
        usage.cache_write_tokens,
    )


async def stream_nodes(
    run: AgentRun[Any, Any],
    *,
    budget: TreeBudget,
    tag: Tag | None = None,
) -> AsyncIterator[TurnSignal]:
    """Yield one agent run's text and tool events, tagging tool calls under `tag`."""
    async for node in run:
        if Agent.is_model_request_node(node):
            budget.spend()
            async with node.stream(run.ctx) as stream:
                async for event in stream:
                    if tag is not None:
                        continue
                    if (
                        isinstance(event, PartStartEvent)
                        and isinstance(event.part, TextPart)
                        and event.part.content
                    ):
                        yield TextDelta(event.part.content)
                    elif isinstance(event, PartDeltaEvent) and isinstance(
                        event.delta, TextPartDelta
                    ):
                        yield TextDelta(event.delta.content_delta)
        elif Agent.is_call_tools_node(node):
            async with node.stream(run.ctx) as stream:
                async for event in stream:
                    if isinstance(event, FunctionToolCallEvent):
                        yield NewPart(tool_call_part(event.part, tag))
                    elif isinstance(event, FunctionToolResultEvent):
                        result = event.part
                        tool_def = (
                            run.ctx.deps.tool_manager.get_tool_def(result.tool_name)
                            if result.tool_name is not None
                            else None
                        )
                        tool_effects = effects.of(tool_def) if tool_def else None
                        yield tool_result(result, tool_effects)
                        for ref in ref_parts(tool_effects, result.content):
                            yield ref
