"""The turn event vocabulary and the node streamer that produces it."""

import enum
import json
from collections.abc import AsyncIterator, Mapping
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
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.usage import RunUsage

type TurnEvent = tuple[str, dict[str, Any]]

TREE_REQUEST_BUDGET = 80
MAX_CONCURRENT_DELEGATIONS = 4
SUMMARY_CAP = 200

# Tool name -> (SSE event name, result key that must be present to fire it).
_REF_EVENTS: dict[str, tuple[str, str]] = {
    "edit_report": ("report-ref", "report_id"),
    "save_report": ("report-ref", "report_id"),
    "attach_figure": ("figure", "figure_id"),
    "show_assumptions": ("figure", "figure_id"),
    "render_plot": ("plot", "kind"),
    "create_figure": ("custom-figure", "figure_id"),
    "regenerate_figure": ("custom-figure", "figure_id"),
    "show_toy_figure": ("custom-figure", "figure_id"),
    "run_toy_script": ("custom-figure", "figure_id"),
    "create_chart": ("chart", "directive"),
}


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


def tool_call_data(part: ToolCallPart) -> dict[str, Any]:
    return {
        "id": part.tool_call_id,
        "name": part.tool_name,
        "args": part.args_as_dict(),
    }


def tool_result_data(part: ToolReturnPart | RetryPromptPart) -> dict[str, Any]:
    return {
        "id": part.tool_call_id,
        "name": part.tool_name,
        "summary": summarize(part.content),
        "result": full_result(part.content),
    }


def ref_event(name: str | None, content: object) -> TurnEvent | None:
    """The chip event a tool result fires, if any."""
    ref = _REF_EVENTS.get(name) if name is not None else None
    if ref is not None and isinstance(content, dict) and ref[1] in content:
        if ref[0] == "report-ref":
            return (ref[0], {k: content.get(k) for k in ("report_id", "name")})
        return (ref[0], content)
    return None


def usage_event(usage: RunUsage) -> TurnEvent:
    """The `usage` event yielded once a run ends."""
    return (
        "usage",
        {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_read_tokens": usage.cache_read_tokens,
            "cache_write_tokens": usage.cache_write_tokens,
        },
    )


async def stream_nodes(
    run: AgentRun[Any, Any],
    *,
    budget: TreeBudget,
    tag: Mapping[str, str] | None = None,
) -> AsyncIterator[TurnEvent]:
    """Iterate one bound agent run's nodes, yielding its text and tool events.

    With `tag` set (a child run) text is dropped and the tag joins every tool event.
    """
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
                        yield ("text-delta", {"delta": event.part.content})
                    elif isinstance(event, PartDeltaEvent) and isinstance(
                        event.delta, TextPartDelta
                    ):
                        yield ("text-delta", {"delta": event.delta.content_delta})
        elif Agent.is_call_tools_node(node):
            async with node.stream(run.ctx) as stream:
                async for event in stream:
                    if isinstance(event, FunctionToolCallEvent):
                        data = tool_call_data(event.part)
                        yield ("tool-call", {**data, **tag} if tag else data)
                    elif isinstance(event, FunctionToolResultEvent):
                        result = event.part
                        data = tool_result_data(result)
                        yield ("tool-result", {**data, **tag} if tag else data)
                        ref = ref_event(result.tool_name, result.content)
                        if ref is not None:
                            yield ref
