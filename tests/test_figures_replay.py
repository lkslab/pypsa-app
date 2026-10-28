"""The replay harness: a synthetic conversation over a solved record, scored
against labels, with a fake provider and from the prior alone."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.schemas.decision import (
    ChoiceAnswer,
    DecisionResponse,
    NoulAnswer,
    ScoreAnswer,
)
from pypsa_app.backend.services.agent.figures.gate import GateConstants
from pypsa_app.backend.services.agent.figures.questions import SCALE
from pypsa_app.backend.services.agent.figures.replay import (
    Label,
    Placement,
    fit,
    load_spec,
    replay,
    score_replay,
)
from tests.helpers.networks import dispatch_network, solved

if TYPE_CHECKING:
    from pathlib import Path

SANKEY = "02-annual-energy-flows"
TREEMAP = "06-cost-treemap"
RELAXED = GateConstants(
    early_extra=0.0,
    base_turn={"scoping": 0.3, "pre-bundle": 0.3, "post-oracle": 0.3},
)


@pytest.fixture(scope="module")
def record_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    record = tmp_path_factory.mktemp("replay") / "opt.record"
    write_network_record(solved(dispatch_network()), record)
    return record


def _transcript() -> list[dict[str, str]]:
    return [
        {"role": "user", "text": "I uploaded my network, what is in it?"},
        {"role": "assistant", "text": "It holds five buses and two carriers."},
        {"role": "user", "text": "Fine. How much does the whole system cost?"},
        {"role": "assistant", "text": "About 4 million a year, mostly wind."},
        {"role": "user", "text": "Where does the energy go?"},
        {"role": "assistant", "text": "Most of it is consumed at a2."},
        {"role": "user", "text": "Thanks, that is all."},
        {"role": "assistant", "text": "Any time."},
    ]


@pytest.fixture
def labels_file(tmp_path: Path, record_dir: Path) -> Path:
    (tmp_path / "chat.json").write_text(json.dumps(_transcript()))
    path = "networks/opt.record"
    doc = {
        "conversation": "chat.json",
        "record": {"dir": str(record_dir), "path": path, "name": "opt"},
        "stage": "post-oracle",
        "candidates": {
            f"{path}#{TREEMAP}": {"ideal": 2, "window": [2, 3]},
            f"{path}#{SANKEY}": {"ideal": 3, "window": [3, 4]},
            f"{path}#09-price-duration-curve": "never",
        },
    }
    labels = tmp_path / "chat.yaml"
    labels.write_text(yaml.safe_dump(doc))
    return labels


class _Scripted:
    """Answers `asked` for the plot the user's last line is about: the
    treemap when it says cost, the sankey when it asks where the energy goes;
    every other plot is `unrelated`."""

    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, state: str, questions: dict[str, Any]) -> DecisionResponse:
        self.calls += 1
        recent = state.split("Recent turns:")[-1].split("Candidates:")[0]
        users = [
            line.lstrip("- ").lower()
            for line in recent.splitlines()
            if line.lstrip("- ").lower().startswith("user")
        ]
        last = users[-1] if users else ""
        wants = (
            "System cost treemap"
            if "cost" in last
            else "Annual energy flows"
            if "energy go" in last
            else None
        )
        wanted_alias = next(
            (
                f"f{key[1:]}"
                for key, question in questions.items()
                if key.startswith("s") and wants and wants in question.instructions
            ),
            None,
        )
        answers: dict[str, Any] = {}
        for key, question in questions.items():
            if key == "pick":
                pick = wanted_alias if wanted_alias in question.options else "none"
                answers[key] = ChoiceAnswer(
                    type="choice", choice=pick, probabilities={pick: 1.0}
                )
            elif key == "act":
                answers[key] = ChoiceAnswer(
                    type="choice", choice="asking", probabilities={"asking": 1.0}
                )
            elif key in ("asks", "mention"):
                answers[key] = NoulAnswer(type="noul", p_yes=0.0)
            else:
                level = (
                    SCALE[-1] if wants and wants in question.instructions else SCALE[1]
                )
                answers[key] = ScoreAnswer(
                    type="score", position=level, probabilities={level: 1.0}
                )
        return DecisionResponse(answers=answers, cost=0.0)


def test_labels_load_into_a_spec(labels_file: Path) -> None:
    spec = load_spec(labels_file)
    assert spec.turns == 4
    assert len(spec.rows) == 14
    assert spec.labels[f"networks/opt.record#{TREEMAP}"] == Label(
        ideal=2, window=(2, 3)
    )
    assert spec.labels["networks/opt.record#09-price-duration-curve"].never


def test_scoring_reads_best_turn_early_and_silence() -> None:
    labels = {
        "a#1": Label(ideal=2, window=(2, 3)),
        "a#2": Label(ideal=4, window=(3, 4)),
        "a#3": Label(),
    }

    class _Spec:
        turns = 5

    spec: Any = _Spec()
    spec.labels = labels
    placements = [
        Placement(2, "a#1", "ref", 0.8),  # on the ideal
        Placement(1, "a#2", "board", 0.5),  # too early
        Placement(4, "a#2", "board", 0.6),  # in the window later
        Placement(5, "a#3", "board", 0.4),  # a never candidate
    ]
    m = score_replay(spec, placements)
    assert m["best_turn"] == 0.5
    assert m["recall"] == 1.0
    assert m["too_early"] == 0.25
    assert m["never_violations"] == 1.0
    # turns 1 and 5 are quiet; both saw a placement
    assert m["silence_precision"] == 0.0
    assert m["per_ten_turns"] == 8.0


async def test_the_prior_alone_fires_nothing_on_plain_turns(labels_file: Path) -> None:
    spec = load_spec(labels_file)
    run = await replay(spec, None, RELAXED)
    assert run.placements == []
    assert all(d.get("fired") == [] for d in run.decisions if "fired" in d)


async def test_a_seed_moment_fires_from_the_prior(labels_file: Path) -> None:
    import dataclasses

    spec = dataclasses.replace(load_spec(labels_file), seed_turns=frozenset({1}))
    run = await replay(spec, None, RELAXED)
    assert run.placements
    assert {p.turn for p in run.placements} == {1}
    assert all(p.tier == "board" for p in run.placements)


async def test_a_scripted_provider_places_figures_where_the_labels_say(
    labels_file: Path,
) -> None:
    spec = load_spec(labels_file)
    decider = _Scripted()
    run = await replay(spec, decider, RELAXED)
    assert decider.calls == spec.turns
    fired = {(p.turn, p.row_id.split("#")[1]) for p in run.placements}
    assert (2, TREEMAP) in fired
    assert (3, SANKEY) in fired
    m = run.metrics
    assert m["recall"] == 1.0
    assert m["too_early"] == 0.0
    assert m["never_violations"] == 0.0


async def test_fit_ranks_points_under_the_too_early_cap(labels_file: Path) -> None:
    spec = load_spec(labels_file)
    ranked = await fit(
        [spec],
        _Scripted(),
        grid={"tau_ref": (0.15, 0.35), "margin_floor": (0.05,)},
        base=RELAXED,
    )
    assert len(ranked) == 2
    assert ranked[0][1]["too_early"] <= 0.1
    assert set(ranked[0][0]) == {"tau_ref", "margin_floor"}
