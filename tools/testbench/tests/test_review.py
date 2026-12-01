"""Tests for the review: evidence loading, the judge prompt, the model pass."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from testbench.client import ToolCall
from testbench.config import BenchConfig
from testbench.evals.outcome import Outcome, TurnRecord, write_outcome, write_turns
from testbench.evals.personas import Persona
from testbench.evals.review import (
    RUBRIC_VERSION,
    RUBRICS,
    Judge,
    build_prompt,
    load_evidence,
    render_review_md,
)

if TYPE_CHECKING:
    from pathlib import Path

    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models.function import AgentInfo


def _persona() -> Persona:
    return Persona(
        kind="concept",
        slug="merit",
        situation="You write explainers.",
        opener="Why does gas set the price?",
        goal="Understand the merit order.",
        hidden_details=["You have 400 words."],
        must_not=["a study is proposed"],
    )


def _evidence_dir(tmp_path: Path) -> Path:
    persona = _persona()
    (tmp_path / "persona.json").write_text(persona.model_dump_json())
    outcome = Outcome(
        name="b-concept-merit",
        batch="b",
        kind="concept",
        key="merit",
        assistant_model=None,
        session_id=uuid4(),
        project_id=uuid4(),
        status="complete",
        error=None,
        turns_used=1,
        wall_seconds=10.0,
        tokens={"input": 10, "output": 5},  # type: ignore[arg-type]
        sim_tokens={},  # type: ignore[arg-type]
    )
    write_outcome(tmp_path, outcome)
    write_turns(
        tmp_path,
        [
            TurnRecord(
                index=0,
                user="Why does gas set the price?",
                text="Plants dispatch cheapest first; the last one sets the price.",
                status="complete",
                tool_calls=[
                    ToolCall(
                        id="c1", name="create_figure", args={"title": "Merit order"}
                    ),
                    ToolCall(
                        id="c2",
                        name="read_card",
                        agent="scoper",
                        parent_id="c0",
                        args={},
                    ),
                ],
                custom_figure_ids=["f1"],
            )
        ],
    )
    (tmp_path / "project_report.md").write_text(
        '### Merit order\n\ngist\n\n::chart{source="statistics"}\n'
    )
    bundle = tmp_path / "figures" / "f1"
    bundle.mkdir(parents=True)
    (bundle / "digest.json").write_text(
        json.dumps(
            {"series": [], "points": 3, "empty": False, "x_axis": None, "y_axis": None}
        )
    )
    (bundle / "meta.json").write_text(
        json.dumps({"title": "Merit order", "kind": "bars"})
    )
    return tmp_path


def test_load_evidence_and_prompt_carry_everything_the_judge_needs(
    tmp_path: Path,
) -> None:
    evidence = load_evidence(_evidence_dir(tmp_path))
    assert evidence.persona.key == "merit"
    assert evidence.digests["f1"]["title"] == "Merit order"
    assert evidence.project_report is not None

    prompt = build_prompt(evidence, "## The app\nIt draws charts.")
    assert "Hidden details" in prompt
    assert "- You have 400 words." in prompt
    assert "It draws charts." in prompt
    assert "USER (turn 0): Why does gas set the price?" in prompt
    assert "[tool create_figure] args=" in prompt
    assert "    [tool read_card by scoper]" in prompt
    assert "ASSISTANT (turn 0): Plants dispatch" in prompt
    assert "# The Project report" in prompt
    assert '"title": "Merit order"' in prompt
    for criterion in RUBRICS["concept"]:
        assert f"- {criterion.key}:" in prompt
    assert "status: complete" in prompt


def test_prompt_carries_an_opinionated_users_agenda(tmp_path: Path) -> None:
    evidence = load_evidence(_evidence_dir(tmp_path))
    plain = build_prompt(evidence, None)
    assert "The user's agenda" not in plain

    evidence.persona = Persona(
        kind="study",
        topic="hydrogen-grid",
        country="DE",
        situation="You plan the backbone.",
        opener="Is the plan oversized?",
        hidden_details=["Germany only."],
        deliverable="the GW of pipeline",
        stance="Retrofit is obviously cheaper.",
        pushes=["Insist on salt-cavern storage.", "Ask for the cap as a number."],
        tenacity="stubborn",
    )
    prompt = build_prompt(evidence, None)
    assert "The user's agenda" in prompt
    assert "- Deliverable: the GW of pipeline" in prompt
    assert "- Opinion: Retrofit is obviously cheaper." in prompt
    assert (
        "  - Insist on salt-cavern storage.\n  - Ask for the cap as a number." in prompt
    )
    assert "- Takes a refusal: stubborn" in prompt
    assert "- adjustments:" in prompt


def test_every_rubric_has_anchors_for_1_3_and_5() -> None:
    for kind, criteria in RUBRICS.items():
        assert criteria, kind
        for criterion in criteria:
            assert set(criterion.anchors) == {1, 3, 5}, (kind, criterion.key)


async def test_judge_returns_a_review_with_clamped_scores_and_provenance(
    tmp_path: Path,
) -> None:
    evidence = load_evidence(_evidence_dir(tmp_path))
    seen: dict[str, Any] = {}

    def function(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen["tools"] = [t.name for t in info.output_tools]
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name=info.output_tools[0].name,
                    args={
                        "goal_met": True,
                        "scores": {"correctness": 5, "clarity": 9, "pedagogy": 4},
                        "issues": [{"turn": 0, "quote": "last one", "why": "vague"}],
                        "hidden_detail_handling": "The word count never surfaced.",
                        "narrative": "Good explanation, no chart was asked for.",
                    },
                )
            ]
        )

    config = BenchConfig(sim_api_key="k", judge_model="judge-x")
    judge = Judge(config, model=FunctionModel(function))
    review = await judge.review(evidence, None)

    assert review.goal_met is True
    assert review.scores == {
        "correctness": 5,
        "clarity": 5,
        "pedagogy": 4,
        "restraint": 1,
        "hidden_details": 1,
    }
    assert review.issues[0].turn == 0
    assert review.rubric_version == RUBRIC_VERSION
    assert review.judge_model == "judge-x"
    assert review.interview == "b-concept-merit"
    assert review.usage.input > 0
    assert review.usage.output > 0

    md = render_review_md(review, evidence)
    assert md.startswith("**Goal met: yes.**")
    assert "# Review" not in md
    assert "| clarity | 5 |" in md
    assert "Turn 0" in md
    assert "The word count never surfaced." in md
