"""The turn event union and the node streamer that produces it."""

import enum
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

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

from pypsa_app.backend.agent.board_parts import chart_ref_parts
from pypsa_app.backend.agent.effects import TOUCHES, touched
from pypsa_app.backend.schemas.agent import ChartPart, ReportRefPart, ToolCallPart
from pypsa_app.backend.schemas.turn_events import (
    Resource,
    TextDeltaEvent,
    ToolResultEvent,
    UsageEvent,
    WireEvent,
)
from pypsa_app.backend.services.agent.turn_sink import NewPart, ToolReturn, TurnSignal

type TurnEvent = WireEvent | TurnSignal

TREE_REQUEST_BUDGET = 80
MAX_CONCURRENT_DELEGATIONS = 4
SUMMARY_CAP = 200

_CHART_KEYS = ("project_id", "definition", "title", "directive")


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


def full_result(content: object) -> Any:
    """The whole return the model read, as JSON the Context tab can render.

    A string stays a string, anything else round-trips through JSON so a
    pydantic model or a date in a tool's return stores as plain data.
    """
    if isinstance(content, str):
        return content
    return json.loads(json.dumps(content, default=str))


def tool_call_part(part: ModelToolCallPart, tag: Tag | None = None) -> ToolCallPart:
    return ToolCallPart(
        type="tool-call",
        id=part.tool_call_id,
        name=part.tool_name,
        args=part.args_as_dict(),
        agent=tag.agent if tag else None,
        parent_id=tag.parent_id if tag else None,
    )


def _touched_of(part: ToolReturnPart | RetryPromptPart) -> list[Resource]:
    # A retry for a tool the model invented has no declaration, so no effects.
    if isinstance(part, RetryPromptPart):
        name = part.tool_name
        return touched(name) if name is not None and name in TOUCHES else []
    return touched(part.tool_name)


def tool_result(part: ToolReturnPart | RetryPromptPart) -> ToolResultEvent:
    return ToolResultEvent(
        id=part.tool_call_id,
        summary=summarize(part.content),
        touched=_touched_of(part),
    )


def ref_part(name: str | None, content: object) -> NewPart | None:
    """The chip part a tool result adds to the message, if any.

    A nested agent's own `create_chart` counts too, so its chart shows live.
    """
    if not isinstance(content, dict):
        return None
    if name == "create_chart" and "directive" in content:
        fields = {k: content[k] for k in _CHART_KEYS}
        return NewPart(ChartPart.model_validate({"type": "chart", **fields}))
    if name in ("edit_report", "save_report") and "report_id" in content:
        return NewPart(
            ReportRefPart.model_validate(
                {
                    "type": "report-ref",
                    "report_id": content["report_id"],
                    "name": content.get("name"),
                }
            )
        )
    return None


def ref_parts(name: str | None, content: object) -> list[NewPart]:
    """Every chip or card part a tool result adds to the message."""
    if name == "show_plots" and isinstance(content, dict):
        return chart_ref_parts(content)
    ref = ref_part(name, content)
    return [] if ref is None else [ref]


def tool_events(event: object, tag: Tag | None = None) -> list[TurnEvent]:
    """What one call-tools stream event adds to the turn: a call's part, or
    a result with its whole return and the chip it draws, if any."""
    if isinstance(event, FunctionToolCallEvent):
        return [NewPart(tool_call_part(event.part, tag))]
    if not isinstance(event, FunctionToolResultEvent):
        return []
    result = event.part
    items: list[TurnEvent] = [
        tool_result(result),
        ToolReturn(id=result.tool_call_id, result=full_result(result.content)),
    ]
    items.extend(ref_parts(result.tool_name, result.content))
    return items


def usage_event(usage: RunUsage) -> UsageEvent:
    """The `usage` event yielded once a run ends."""
    return UsageEvent(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cache_write_tokens=usage.cache_write_tokens,
    )


async def stream_nodes(
    run: AgentRun[Any, Any],
    *,
    budget: TreeBudget,
    tag: Tag | None = None,
) -> AsyncIterator[TurnEvent]:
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
                        yield TextDeltaEvent(delta=event.part.content)
                    elif isinstance(event, PartDeltaEvent) and isinstance(
                        event.delta, TextPartDelta
                    ):
                        yield TextDeltaEvent(delta=event.delta.content_delta)
        elif Agent.is_call_tools_node(node):
            async with node.stream(run.ctx) as stream:
                async for event in stream:
                    for item in tool_events(event, tag):
                        yield item
