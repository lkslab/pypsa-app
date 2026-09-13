"""The turn event protocol's shared vocabulary.

A turn streams `(event, data)` pairs. The outer loop builds them from the
run's own tool calls; a nested agent (see `subagent.py`) builds the same
shapes for its calls and tags them with its name, so the chat and the Context
tab show one call list whether a tool ran on the outer agent or inside a
subagent. Both sides build their dicts here so the shapes cannot drift.
"""

import json
from typing import Any

from pydantic_ai.messages import RetryPromptPart, ToolCallPart, ToolReturnPart

type TurnEvent = tuple[str, dict[str, Any]]

# A tool result's summary is a preview for the chat, never the whole payload.
SUMMARY_CAP = 200


def summarize(content: object) -> str:
    text = json.dumps(content, default=str) if not isinstance(content, str) else content
    return text[:SUMMARY_CAP]


def full_result(content: object) -> Any:
    """The whole return the model read, as JSON the Context tab can render.

    A string stays a string; anything else round-trips through JSON so a
    pydantic model or a date in a tool's return stores as plain data. This is
    what the Context tab shows when a reader expands a call, in particular a
    dispatch's brief, so it is never cut.
    """
    if isinstance(content, str):
        return content
    return json.loads(json.dumps(content, default=str))


def tool_call_data(part: ToolCallPart) -> dict[str, Any]:
    """The `tool-call` event's data for one call the model made."""
    return {
        "id": part.tool_call_id,
        "name": part.tool_name,
        "args": part.args_as_dict(),
    }


def tool_result_data(part: ToolReturnPart | RetryPromptPart) -> dict[str, Any]:
    """The `tool-result` event's data for one call's return or retry prompt."""
    return {
        "id": part.tool_call_id,
        "name": part.tool_name,
        "summary": summarize(part.content),
        "result": full_result(part.content),
    }
