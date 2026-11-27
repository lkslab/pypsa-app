"""The prompt document and prompt diff: a turn's first model request as text.

`prompt_document` reconstructs the system instructions and tool definitions the
model actually saw on the earliest `chat` span of a turn's trace, in a fixed
layout, so two turns' `text` can be diffed meaningfully. `prompt_diff` is that
diff, over the assembled `text` of two documents (possibly from different
turns or different sessions).
"""

from __future__ import annotations

import difflib
import json
from typing import TYPE_CHECKING, Any

from testbench.schemas import PromptDiff, PromptDocument
from testbench.turns import span_detail

if TYPE_CHECKING:
    from testbench.otlp import SpanRecord

_OPERATION_ATTR = "gen_ai.operation.name"
_CHAT_OPERATION = "chat"
_INSTRUCTIONS_ATTR = "gen_ai.system_instructions"
_TOOLS_ATTR = "gen_ai.tool.definitions"


class NoModelRequest(Exception):  # noqa: N818 - name fixed by the task's contract
    """The turn's trace carries no `chat` span (no model request) yet."""


def _instructions_text(parts: list[dict[str, Any]]) -> str:
    """Every system-instructions part's `content`, joined by a blank line."""
    return "\n\n".join(str(part.get("content", "")) for part in parts)


def _tool_section(tool: dict[str, Any]) -> str:
    name = tool.get("name", "")
    description = tool.get("description", "")
    parameters = json.dumps(tool.get("parameters", {}), indent=2, sort_keys=True)
    return f"## {name}\n\n{description}\n\n```json\n{parameters}\n```"


def _assemble_text(instructions: str, tools: list[dict[str, Any]]) -> str:
    tool_sections = "\n\n".join(_tool_section(tool) for tool in tools)
    return f"# System instructions\n\n{instructions}\n\n# Tools\n\n{tool_sections}"


def _first_chat_span(spans: list[SpanRecord]) -> SpanRecord:
    """The earliest-starting `chat`-operation span in `spans`.

    Raises `NoModelRequest` when the trace has none - the turn hasn't reached
    a model request yet (e.g. only the `turn` span has arrived so far).
    """
    chat_spans = [
        span
        for span in spans
        if span.attributes.get(_OPERATION_ATTR) == _CHAT_OPERATION
    ]
    if not chat_spans:
        raise NoModelRequest
    return min(chat_spans, key=lambda span: span.start_ns)


def prompt_document(
    session_id: str, message_id: str, spans: list[SpanRecord]
) -> PromptDocument:
    """The turn's prompt document, from its trace's first model request span."""
    chat_span = _first_chat_span(spans)
    detail = span_detail(chat_span)

    instructions_parts = detail.attributes.get(_INSTRUCTIONS_ATTR) or []
    tools = detail.attributes.get(_TOOLS_ATTR) or []
    instructions = _instructions_text(instructions_parts)
    tool_names = [str(tool.get("name", "")) for tool in tools]

    return PromptDocument(
        session_id=session_id,
        message_id=message_id,
        span_id=chat_span.span_id,
        model=detail.model,
        instructions=instructions,
        tools=tool_names,
        text=_assemble_text(instructions, tools),
    )


def prompt_diff(a: PromptDocument, b: PromptDocument) -> PromptDiff:
    """Unified diff of `a.text` against `b.text`; headers name each side's ref."""
    lines = difflib.unified_diff(
        a.text.splitlines(),
        b.text.splitlines(),
        fromfile=f"{a.session_id}/{a.message_id}",
        tofile=f"{b.session_id}/{b.message_id}",
        lineterm="",
    )
    return PromptDiff(a=a, b=b, diff="\n".join(lines))
