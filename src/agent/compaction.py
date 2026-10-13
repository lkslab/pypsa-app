"""Context compaction: when a finished turn is too large, and the summary of it."""

import json
import logging
from collections.abc import Mapping

from pydantic_ai import Agent
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)

from agent import telemetry
from agent.context import TREE
from agent.llm import build_model
from agent_contract.schemas import ModelConfig, role_config

logger = logging.getLogger(__name__)

# Context size a finished turn must reach before the history is summarised.
COMPACT_AT_TOKENS = 100_000
# Chars of one tool result kept in the transcript sent for summarising.
TRANSCRIPT_RESULT_CAP = 2000

compaction_agent: Agent[None, str] = Agent(instructions=TREE.render("compaction"))


def context_tokens(messages: list[ModelMessage]) -> int:
    """The context size the run ended at: input plus output tokens of the last
    response, 0 when no response reports usage."""
    for message in reversed(messages):
        if isinstance(message, ModelResponse) and message.usage.has_values():
            return message.usage.input_tokens + message.usage.output_tokens
    return 0


def _content(content: object) -> str:
    return content if isinstance(content, str) else json.dumps(content, default=str)


def render_transcript(messages: list[ModelMessage]) -> str:
    """A plain-text transcript of `messages`.

    Text stays verbatim, a tool call renders as its name plus JSON args and a
    tool result is cut to `TRANSCRIPT_RESULT_CAP` chars. Plain text, because
    providers reject tool-use blocks on a request that defines no tools.
    """
    lines: list[str] = []
    for message in messages:
        if isinstance(message, ModelRequest):
            for request_part in message.parts:
                if isinstance(request_part, UserPromptPart):
                    lines.append(f"user: {_content(request_part.content)}")
                elif isinstance(request_part, ToolReturnPart):
                    result = _content(request_part.content)[:TRANSCRIPT_RESULT_CAP]
                    lines.append(f"tool result ({request_part.tool_name}): {result}")
        else:
            for response_part in message.parts:
                if isinstance(response_part, TextPart):
                    lines.append(f"assistant: {response_part.content}")
                elif isinstance(response_part, ToolCallPart):
                    args = json.dumps(response_part.args_as_dict(), default=str)
                    lines.append(f"assistant called {response_part.tool_name}: {args}")
    return "\n\n".join(lines)


async def summarize(
    roles: Mapping[str, ModelConfig],
    messages: list[ModelMessage],
    *,
    session_id: str,
) -> str | None:
    """A hand-off summary of `messages`, None on an empty answer or a failure.

    Never raises: a failure logs a WARNING carrying the session id.
    """
    try:
        model = build_model(role_config(roles, "chat"))
        with telemetry.role_span("compaction"):
            result = await compaction_agent.run(
                render_transcript(messages), model=model
            )
    except Exception:
        logger.warning(
            "Compaction failed", extra={"session_id": session_id}, exc_info=True
        )
        return None
    return result.output.strip() or None
