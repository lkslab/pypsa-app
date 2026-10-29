"""Compaction: when a turn ends too large, and the summary request it sends."""

import logging

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from pypsa_app.backend.agent.compaction import (
    TRANSCRIPT_RESULT_CAP,
    context_tokens,
    render_transcript,
    summarize,
)
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.schemas.turn import ModelConfig
from tests.helpers.agent_llm import patch_build_model

ROLES = {"chat": ModelConfig(model="m", api_key="k", base_url="http://llm")}


def _response(
    text: str, input_tokens: int = 0, output_tokens: int = 0
) -> ModelResponse:
    return ModelResponse(
        parts=[TextPart(content=text)],
        usage=RequestUsage(input_tokens=input_tokens, output_tokens=output_tokens),
    )


def test_context_tokens_reads_the_last_response() -> None:
    messages: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart(content="a")]),
        _response("x", 10, 5),
        ModelRequest(parts=[UserPromptPart(content="b")]),
        _response("y", 400, 20),
    ]
    assert context_tokens(messages) == 420


def test_context_tokens_is_zero_without_usage() -> None:
    messages: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart(content="a")]),
        _response("x"),
    ]
    assert context_tokens(messages) == 0
    assert context_tokens([]) == 0


def test_the_transcript_caps_tool_results_and_keeps_text() -> None:
    messages: list[ModelMessage] = [
        ModelRequest(parts=[UserPromptPart(content="load the network")]),
        ModelResponse(
            parts=[
                TextPart(content="Loading it."),
                ToolCallPart(
                    tool_name="load", args={"path": "a.nc"}, tool_call_id="c1"
                ),
            ]
        ),
        ModelRequest(
            parts=[
                ToolReturnPart(
                    tool_name="load",
                    content="z" * (TRANSCRIPT_RESULT_CAP + 500),
                    tool_call_id="c1",
                )
            ]
        ),
        _response("Done."),
    ]
    text = render_transcript(messages)

    assert "load the network" in text
    assert "Loading it." in text
    assert "Done." in text
    assert "load" in text
    assert '"path": "a.nc"' in text
    assert "z" * TRANSCRIPT_RESULT_CAP in text
    assert "z" * (TRANSCRIPT_RESULT_CAP + 1) not in text


async def test_summarize_returns_the_stripped_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[ModelMessage]] = []

    async def reply(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(messages)
        return ModelResponse(parts=[TextPart(content="  the summary \n")])

    patch_build_model(monkeypatch, FunctionModel(reply))
    out = await summarize(
        ROLES,
        [ModelRequest(parts=[UserPromptPart(content="hello there")])],
        session_id="s1",
    )

    assert out == "the summary"
    assert "hello there" in str(seen[0][-1].parts[-1].content)  # type: ignore[union-attr]


async def test_summarize_swallows_a_model_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def boom(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise RuntimeError("provider down")

    patch_build_model(monkeypatch, FunctionModel(boom))
    with caplog.at_level(logging.WARNING):
        out = await summarize(
            ROLES,
            [ModelRequest(parts=[UserPromptPart(content="x")])],
            session_id="s1",
        )

    assert out is None
    assert any(r.levelno == logging.WARNING and r.exc_info for r in caplog.records)


async def test_summarize_returns_none_on_an_empty_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def blank(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(content="  ")])

    patch_build_model(monkeypatch, FunctionModel(blank))
    out = await summarize(
        ROLES, [ModelRequest(parts=[UserPromptPart(content="x")])], session_id="s1"
    )
    assert out is None


def test_the_compaction_fragments_render() -> None:
    assert TREE.render("compaction")
    history = TREE.render("compacted-history", summary="S")
    assert "$" not in history
    assert "S" in history
