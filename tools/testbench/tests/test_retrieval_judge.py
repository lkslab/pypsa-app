"""The retrieval answer judge: verdicts, failure handling and the prompt."""

from __future__ import annotations

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from testbench.config import BenchConfig
from testbench.evals.retrieval.gold import GoldCase, GoldFact
from testbench.evals.retrieval.judge import AnswerJudge
from tests.conftest import answer_model

CASE = GoldCase(
    id="c1",
    model="pypsa-eur",
    kind="fact",
    question="How is gas priced?",
    facts=[
        GoldFact(card="carriers/gas", section="Costs", claim="Gas costs 20 EUR/MWh"),
        GoldFact(card="carriers/gas", key="efficiency", claim="Efficiency is 0.5"),
    ],
    units=["EUR/MWh"],
)


@pytest.mark.parametrize("verdict", ["pass", "fail", "unknown"])
async def test_verdicts(verdict: str) -> None:
    judge = AnswerJudge(BenchConfig(), model=answer_model(verdict, f"why {verdict}"))
    result = await judge.judge(CASE, "an answer")
    assert result.verdict == verdict
    assert result.reason == f"why {verdict}"
    assert result.judge_model == judge.model_name


async def test_model_failure_is_unknown() -> None:
    def boom(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise RuntimeError("down")

    judge = AnswerJudge(BenchConfig(), model=FunctionModel(boom))
    result = await judge.judge(CASE, "an answer")
    assert result.verdict == "unknown"
    assert result.reason == f"the judge failed: {RuntimeError('down')!r}"


async def test_prompt_lists_facts_and_units() -> None:
    seen: list[str] = []

    def function(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(str(messages[0].parts[-1].content))  # type: ignore[union-attr]
        args = {"verdict": "pass", "reason": "ok"}
        return ModelResponse(
            parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=args)]
        )

    await AnswerJudge(BenchConfig(), model=FunctionModel(function)).judge(
        CASE, "the answer text"
    )
    prompt = seen[0]
    assert "How is gas priced?" in prompt
    assert "1. [carriers/gas Costs] Gas costs 20 EUR/MWh" in prompt
    assert "2. [carriers/gas efficiency] Efficiency is 0.5" in prompt
    assert "EUR/MWh" in prompt.split("Units")[1]
    assert "the answer text" in prompt
