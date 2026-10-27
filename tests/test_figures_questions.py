"""The figure questions: their text (golden), batching and the seed variant."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

from pydantic import TypeAdapter

from pypsa_app.backend.schemas.decision import ChoiceAnswer, DecisionQuestion
from pypsa_app.backend.services.agent.figures.candidates import MAX_CANDIDATES
from pypsa_app.backend.services.agent.figures.choices import chosen
from pypsa_app.backend.services.agent.figures.questions import (
    BATCH,
    DIALOGUE_ACTS,
    LEVEL_NAMES,
    SCALE,
    build_questions,
    level_index,
)
from tests.helpers.figures import SANKEY, THREE

GOLDEN = Path(__file__).parent / "fixtures" / "figures" / "questions.golden.json"
_ADAPTER = TypeAdapter(list[dict[str, DecisionQuestion]])


def test_turn_questions_match_the_golden_file() -> None:
    """Three candidates in turn mode, as the decision model sees them; set
    UPDATE_GOLDEN=1 to rewrite the file after a wording change."""
    batches = build_questions(THREE, mode="turn")
    rendered = json.dumps(_ADAPTER.dump_python(batches, mode="json"), indent=2) + "\n"
    if os.environ.get("UPDATE_GOLDEN"):
        GOLDEN.write_text(rendered)
    assert rendered == GOLDEN.read_text()


def test_a_turn_request_holds_pick_dialogue_and_one_score_per_candidate() -> None:
    (batch,) = build_questions(THREE, mode="turn")
    assert list(batch) == ["pick", "act", "asks", "s1", "s2", "s3"]
    pick = batch["pick"]
    assert pick.type == "choice"
    assert pick.options == ["f1", "f2", "f3", "none"]
    assert batch["act"].type == "choice"
    assert batch["act"].options == list(DIALOGUE_ACTS)
    assert batch["asks"].type == "noul"
    s2 = batch["s2"]
    assert s2.type == "score"
    assert s2.scale == list(SCALE)
    assert "f2 (System cost treemap, elec 2030)" in s2.instructions


def test_mention_is_asked_only_after_a_decision_fired() -> None:
    (batch,) = build_questions(
        THREE, mode="turn", previous_fired=("Annual energy flows",)
    )
    assert batch["mention"].type == "noul"
    assert "Annual energy flows" in batch["mention"].instructions
    assert "mention" not in build_questions(THREE, mode="turn")[0]


def test_seed_mode_drops_the_dialogue_questions_and_rewrites_pick() -> None:
    (batch,) = build_questions(THREE, mode="seed", previous_fired=("x",))
    assert list(batch) == ["pick", "s1", "s2", "s3"]
    assert "introduce" in batch["pick"].instructions
    assert "Results board" in batch["s1"].instructions
    turn_pick = build_questions(THREE, mode="turn")[0]["pick"]
    assert turn_pick.instructions != batch["pick"].instructions


def test_batches_hold_at_most_forty_questions() -> None:
    many = [replace(SANKEY, alias=f"f{i}", row_id=f"r{i}") for i in range(1, 61)]
    batches = build_questions(many, mode="turn")
    assert all(len(b) <= BATCH for b in batches)
    assert sum(len(b) for b in batches) == 60 + 3
    assert list(batches[0])[:3] == ["pick", "act", "asks"]
    assert [k for b in batches for k in b if k.startswith("s")] == [
        f"s{i}" for i in range(1, 61)
    ]
    assert "pick" not in batches[1]


def test_the_candidate_cap_fits_one_batch_with_mention() -> None:
    many = [
        replace(SANKEY, alias=f"f{i}", row_id=f"r{i}")
        for i in range(1, MAX_CANDIDATES + 1)
    ]
    assert len(build_questions(many, mode="turn", previous_fired=("x",))) == 1


def test_no_candidates_no_questions() -> None:
    assert build_questions((), mode="turn") == []


def test_level_index_reads_entries_and_bare_names() -> None:
    assert [level_index(e) for e in SCALE] == [0, 1, 2, 3, 4]
    assert [level_index(n) for n in LEVEL_NAMES] == [0, 1, 2, 3, 4]


def test_a_field_left_to_the_model_is_asked_in_the_first_request() -> None:
    choices = {
        "f2": {"family": {"heat": "Heat in a building", "power": "Firm power"}},
        "f9": {"family": {"x": "a candidate that is not in the decision"}},
    }
    (batch,) = build_questions(THREE, mode="turn", choices=choices)
    assert list(batch) == ["pick", "act", "asks", "f2_family", "s1", "s2", "s3"]
    question = batch["f2_family"]
    assert question.type == "choice"
    assert question.options == ["heat", "power"]
    assert "If figure f2 (System cost treemap, elec 2030)" in question.instructions
    assert "heat: Heat in a building; power: Firm power" in question.instructions
    # a seed has no conversation to choose for: the baseline stands
    (seed,) = build_questions(THREE, mode="seed", choices=choices)
    assert "f2_family" not in seed


def test_only_an_offered_value_is_taken() -> None:
    choices = {"f1": {"family": {"heat": "", "power": ""}}}

    def answer(choice: str) -> dict[str, ChoiceAnswer]:
        return {
            "f1_family": ChoiceAnswer(
                type="choice", choice=choice, probabilities={choice: 1.0}
            )
        }

    assert chosen(answer("power"), "f1", choices) == {"family": "power"}
    assert chosen(answer("fusion"), "f1", choices) == {}
    assert chosen(None, "f1", choices) == {}
    assert chosen(answer("power"), "f2", choices) == {}
