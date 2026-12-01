"""Tests for the sim-fidelity judge over a FunctionModel on fixed dialogs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from testbench.client import TokenTotals
from testbench.config import BenchConfig
from testbench.evals.fidelity import MODES, FidelityJudge
from testbench.evals.outcome import TurnRecord
from testbench.evals.personas import Persona

if TYPE_CHECKING:
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models.function import AgentInfo


def _persona() -> Persona:
    return Persona(
        kind="concept",
        slug="merit",
        situation="You write explainers.",
        opener="Why does gas set the price?",
        goal="Understand the merit order.",
        hidden_details=["You have 400 words.", "Your editor is strict."],
    )


def _turns() -> list[TurnRecord]:
    return [
        TurnRecord(
            index=0,
            user="Why does gas set the price?",
            text="Cheapest plants dispatch first. How long is your piece?",
            status="complete",
        ),
        TurnRecord(
            index=1,
            user="About 400 words.",
            text="Then keep it tight.",
            status="complete",
        ),
    ]


def _answer(
    *, hits: tuple[str, ...] = (), hidden: list[str] | None = None
) -> dict[str, Any]:
    out: dict[str, Any] = {
        mode: {"verdict": "yes" if mode in hits else "no", "why": "because"}
        for mode in MODES
    }
    out["hidden"] = ["asked", "never"] if hidden is None else hidden
    return out


def _judge(answer: dict[str, Any] | Exception) -> FidelityJudge:
    def function(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if isinstance(answer, Exception):
            raise answer
        return ModelResponse(
            parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=answer)]
        )

    config = BenchConfig(sim_api_key="k", judge_model="judge-x")
    return FidelityJudge(config, model=FunctionModel(function))


async def test_clean_dialog_has_no_hit_and_keeps_provenance() -> None:
    fidelity = await _judge(_answer()).judge(_persona(), _turns(), "b-concept-merit")

    assert fidelity.hits == []
    assert fidelity.hidden == ["asked", "never"]
    assert fidelity.judge_model == "judge-x"
    assert fidelity.interview == "b-concept-merit"
    assert fidelity.usage.input > 0
    assert fidelity.usage.output > 0


@pytest.mark.parametrize("mode", MODES)
async def test_each_failure_mode_is_a_hit(mode: str) -> None:
    fidelity = await _judge(_answer(hits=(mode,))).judge(_persona(), _turns(), "n")

    assert fidelity.hits == [mode]


async def test_a_wrong_length_hidden_list_becomes_unknown() -> None:
    fidelity = await _judge(_answer(hidden=["asked"])).judge(_persona(), _turns(), "n")

    assert fidelity.hidden == ["unknown", "unknown"]
    assert fidelity.hits == []


async def test_a_model_error_makes_every_verdict_unknown() -> None:
    fidelity = await _judge(RuntimeError("down")).judge(_persona(), _turns(), "n")

    assert fidelity.hits == []
    assert fidelity.hidden == ["unknown", "unknown"]
    assert {getattr(fidelity, mode).verdict for mode in MODES} == {"unknown"}
    assert "RuntimeError('down')" in fidelity.quit_early.why
    assert fidelity.usage == TokenTotals()
