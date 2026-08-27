"""Translate one PydanticAI run into the SSE event protocol."""

import json
import logging
from collections.abc import AsyncIterator

import httpx
from pydantic_ai import Agent
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    UserPromptPart,
)

from agent.llm import build_model
from agent.schemas import ChatMessage, TurnRequest
from agent.tools import TurnDeps, agent

logger = logging.getLogger(__name__)


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _to_history(messages: list[ChatMessage]) -> list[ModelMessage]:
    history: list[ModelMessage] = []
    for message in messages[:-1]:
        if message.role == "user":
            history.append(
                ModelRequest(parts=[UserPromptPart(content=message.content)])
            )
        else:
            history.append(ModelResponse(parts=[TextPart(content=message.content)]))
    return history


def _summarize(content: object) -> str:
    text = json.dumps(content, default=str) if not isinstance(content, str) else content
    return text[:200]


async def turn_events(request: TurnRequest) -> AsyncIterator[str]:
    """Run one turn and yield SSE-framed events, ending with exactly one `done`.

    Building the model from the per-turn config runs inside the try along with the
    run itself, so a bad config (e.g. no API key) becomes an `error` event instead of
    an unhandled exception on the stream.
    """
    async with httpx.AsyncClient(timeout=30.0) as http:
        deps = TurnDeps(
            app_base_url=request.app.base_url.rstrip("/"),
            turn_token=request.app.turn_token,
            http=http,
            exec_config=request.exec,
            project=request.project,
        )
        try:
            model = build_model(request.model)
            prompt = request.messages[-1].content
            history = _to_history(request.messages)
            async with agent.iter(
                prompt, deps=deps, model=model, message_history=history
            ) as run:
                async for node in run:
                    if Agent.is_model_request_node(node):
                        async with node.stream(run.ctx) as stream:
                            async for event in stream:
                                if (
                                    isinstance(event, PartStartEvent)
                                    and isinstance(event.part, TextPart)
                                    and event.part.content
                                ):
                                    yield _sse(
                                        "text-delta", {"delta": event.part.content}
                                    )
                                elif isinstance(event, PartDeltaEvent) and isinstance(
                                    event.delta, TextPartDelta
                                ):
                                    yield _sse(
                                        "text-delta",
                                        {"delta": event.delta.content_delta},
                                    )
                    elif Agent.is_call_tools_node(node):
                        async with node.stream(run.ctx) as stream:
                            async for event in stream:
                                if isinstance(event, FunctionToolCallEvent):
                                    yield _sse(
                                        "tool-call",
                                        {
                                            "id": event.part.tool_call_id,
                                            "name": event.part.tool_name,
                                            "args": event.part.args_as_dict(),
                                        },
                                    )
                                elif isinstance(event, FunctionToolResultEvent):
                                    result = event.part
                                    yield _sse(
                                        "tool-result",
                                        {
                                            "id": result.tool_call_id,
                                            "name": result.tool_name,
                                            "summary": _summarize(result.content),
                                        },
                                    )
                                    if (
                                        result.tool_name == "save_report"
                                        and isinstance(result.content, dict)
                                        and "report_id" in result.content
                                    ):
                                        yield _sse(
                                            "report-created",
                                            {
                                                "report_id": result.content[
                                                    "report_id"
                                                ],
                                                "name": result.content.get("name", ""),
                                            },
                                        )
                                    if (
                                        result.tool_name == "snakemake"
                                        and isinstance(result.content, dict)
                                        and "run_id" in result.content
                                    ):
                                        yield _sse(
                                            "run-created",
                                            {
                                                "run_id": result.content["run_id"],
                                                "name": result.content.get("name", ""),
                                            },
                                        )
            usage = run.usage
            yield _sse(
                "usage",
                {
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                },
            )
        except Exception as e:
            logger.exception("Turn failed")
            yield _sse("error", {"kind": "provider", "message": str(e)[:500]})
        yield _sse("done", {})
