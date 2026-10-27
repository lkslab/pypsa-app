"""The figure gate: values from answers or the prior, the cost of now, and
which candidates fire at which tier."""

from __future__ import annotations

import math
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.services.agent.figures.gate import (
    DEFAULT_CONSTANTS,
    TOP_LEVEL,
    GateContext,
    cost,
    expected_level,
    fatigue,
    gate,
    margin,
    score,
)
from pypsa_app.backend.services.agent.figures.questions import SCALE
from tests.helpers.figures import (
    DURATION,
    SANKEY,
    THREE,
    TREEMAP,
    act_answer,
    noul,
    one_hot,
    pick_answer,
    score_answer,
)

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.decision import DecisionAnswer

POST_ORACLE_TURN = GateContext(mode="turn", stage="post-oracle", turn_index=5)


def _answers(
    levels: dict[str, str | dict[str, float]],
    *,
    p_none: float,
    act: str = "asking",
    asks: float = 0.0,
) -> dict[str, DecisionAnswer]:
    answers: dict[str, DecisionAnswer] = {
        "pick": pick_answer(
            {**dict.fromkeys(levels, (1 - p_none) / len(levels)), "none": p_none}
        ),
        "act": act_answer(act),
        "asks": noul(asks),
    }
    for alias, level in levels.items():
        answers[f"s{alias[1:]}"] = (
            one_hot(level) if isinstance(level, str) else score_answer(level)
        )
    return answers


# expected_level


def test_a_one_hot_answer_has_its_level_and_no_entropy() -> None:
    assert expected_level(one_hot("supports")) == (3.0, 0.0)
    assert expected_level(one_hot("asked")) == (TOP_LEVEL, 0.0)


def test_a_uniform_answer_sits_mid_scale_at_maximum_entropy() -> None:
    expected, entropy = expected_level(
        score_answer(
            dict.fromkeys(
                ("distracting", "unrelated", "nice to have", "supports", "asked"), 0.2
            )
        )
    )
    assert expected == pytest.approx(2.0)
    assert entropy == pytest.approx(math.log(len(SCALE)))


def test_probabilities_are_renormalised_and_bare_names_accepted() -> None:
    answer = score_answer({"supports": 2.0, "asked": 2.0})
    expected, entropy = expected_level(answer)
    assert expected == pytest.approx(3.5)
    assert entropy == pytest.approx(math.log(2))
    bare = answer.model_copy(update={"probabilities": {"supports": 0.5, "asked": 0.5}})
    assert expected_level(bare)[0] == pytest.approx(3.5)


def test_an_answer_without_probabilities_is_one_hot_on_its_position() -> None:
    answer = one_hot("nice to have").model_copy(update={"probabilities": {}})
    assert expected_level(answer) == (2.0, 0.0)


# score


def test_scores_read_the_level_and_the_pick_answers_none_vote() -> None:
    answers = _answers({"f1": "supports", "f2": "asked"}, p_none=0.2)
    scored = score((SANKEY, TREEMAP), answers)
    assert [s.candidate.alias for s in scored] == ["f1", "f2"]
    assert scored[0].value == pytest.approx(0.75 * 0.8)
    assert scored[1].value == pytest.approx(1.0 * 0.8)
    assert all(s.p_none == pytest.approx(0.2) for s in scored)


def test_novelty_stage_fit_and_open_inputs_scale_the_value() -> None:
    answers = _answers({"f3": "asked"}, p_none=0.0)
    (scored,) = score((DURATION,), answers)
    # novelty .5, stage_fit 1, inputs_open .5 -> (1 - .25)
    assert scored.value == pytest.approx(1.0 * 0.5 * 1.0 * 0.75)


def test_without_answers_the_prior_and_the_none_floor_stand_in() -> None:
    scored = score(THREE, None)
    assert scored[0].value == pytest.approx(0.60 * (1 - DEFAULT_CONSTANTS.none_floor))
    assert scored[0].expected == pytest.approx(0.60 * TOP_LEVEL)
    assert scored[0].entropy == 0.0
    # a missing score falls back for that candidate alone
    partial = score(THREE, _answers({"f1": "asked"}, p_none=0.1))
    assert partial[0].value == pytest.approx(0.9)
    assert partial[1].value == pytest.approx(0.60 * (1 - DEFAULT_CONSTANTS.none_floor))


# cost and fatigue


def test_the_cost_adds_its_named_terms() -> None:
    answers = _answers({"f1": "supports"}, p_none=0.3, act="deciding", asks=0.5)
    total, terms = cost(POST_ORACLE_TURN, answers)
    assert terms["base"] == 0.05
    assert terms["interrupt"] == 0.10
    assert terms["reply_asks"] == pytest.approx(0.025)
    assert terms["early"] == 0.0
    assert terms["breakpoint"] == 0.0
    assert total == pytest.approx(0.05 + 0.10 + 0.025)


def test_answering_a_question_costs_no_interruption() -> None:
    answers = _answers({"f1": "supports"}, p_none=0.3, act="answering")
    _, terms = cost(POST_ORACLE_TURN, answers)
    assert terms["interrupt"] == 0.0


def test_an_event_charges_neither_the_act_nor_the_question() -> None:
    answers = _answers({"f1": "supports"}, p_none=0.3, act="answering", asks=0.7)
    ctx = GateContext(mode="event", stage="scoping", turn_index=2)
    total, terms = cost(ctx, answers)
    assert terms["interrupt"] == 0.0
    assert terms["reply_asks"] == 0.0
    assert terms["early"] == 0.0
    assert total == pytest.approx(0.20 - 0.45)


def test_the_first_turns_cost_extra_and_breakpoints_pay_back() -> None:
    early, _ = cost(replace(POST_ORACLE_TURN, turn_index=0), None)
    assert early == pytest.approx(0.05 + 0.10)
    event, terms = cost(GateContext(mode="event", stage="post-oracle"), None)
    assert event == pytest.approx(0.20 - 0.45)
    assert terms["new_network"] == 0.0
    fresh, _ = cost(
        GateContext(mode="event", stage="post-oracle", new_network=True), None
    )
    assert fresh == pytest.approx(0.20 - 0.45 - 0.20)
    seed, _ = cost(GateContext(mode="seed", stage="scoping"), None)
    assert seed == pytest.approx(0.25 - 0.45)


def test_fatigue_decays_over_the_turns_since_the_last_figure() -> None:
    assert fatigue(POST_ORACLE_TURN) == 0.0
    just_now = fatigue(replace(POST_ORACLE_TURN, turns_since_figure=0))
    assert just_now == pytest.approx(0.15)
    later = fatigue(replace(POST_ORACLE_TURN, turns_since_figure=3))
    assert later == pytest.approx(0.15 / math.e)
    much_later = fatigue(replace(POST_ORACLE_TURN, turns_since_figure=9))
    assert much_later < 0.02
    ignored = fatigue(replace(POST_ORACLE_TURN, turns_since_figure=0, ignored=2))
    assert ignored == pytest.approx(0.45)


def test_the_margin_grows_with_the_entropy() -> None:
    assert margin(0.0) == pytest.approx(0.05)
    assert margin(math.log(len(SCALE))) == pytest.approx(0.15)


# gate: worked examples


def test_a_supporting_figure_while_the_user_answers_fires() -> None:
    answers = _answers({"f1": "supports"}, p_none=0.3, act="answering")
    outcome = gate(score((SANKEY,), answers), POST_ORACLE_TURN, answers=answers)
    # value .525 against cost .05 + delta .05: well over the margin
    assert [(f.alias, f.tier) for f in outcome.fired] == [("f1", "ref")]
    assert outcome.cost == pytest.approx(0.05)
    assert outcome.skipped is None


def test_a_figure_the_model_doubts_while_the_user_answers_stays_silent() -> None:
    answers = _answers({"f1": "nice to have"}, p_none=0.75, act="answering")
    outcome = gate(score((SANKEY,), answers), POST_ORACLE_TURN, answers=answers)
    # value .125 against cost .05 + delta .05: under the margin .05
    assert outcome.fired == ()


def test_a_figure_the_user_asks_for_fires_as_a_chart_ref() -> None:
    answers = _answers({"f1": "asked"}, p_none=0.05, act="answering")
    outcome = gate(score((SANKEY,), answers), POST_ORACLE_TURN, answers=answers)
    assert [(f.alias, f.tier) for f in outcome.fired] == [("f1", "ref")]
    assert outcome.fired[0].row_id == SANKEY.row_id


def test_a_lead_under_tau_ref_lands_on_the_board_only() -> None:
    # value .25 against cost .05: fires (lead .15), but .20 is under tau_ref
    answers = _answers({"f1": "nice to have"}, p_none=0.5, act="asking")
    outcome = gate(score((SANKEY,), answers), POST_ORACLE_TURN, answers=answers)
    assert [(f.alias, f.tier) for f in outcome.fired] == [("f1", "board")]


def test_fatigue_right_after_a_figure_silences_what_fired_before() -> None:
    # value .26: clears cost .05 + delta .05 rested, not with fatigue .15 on top
    answers = _answers({"f1": "supports"}, p_none=0.65, act="asking")
    rested = gate(score((SANKEY,), answers), POST_ORACLE_TURN, answers=answers)
    assert len(rested.fired) == 1
    tired = gate(
        score((SANKEY,), answers),
        replace(POST_ORACLE_TURN, turns_since_figure=0),
        answers=answers,
    )
    assert tired.fired == ()
    recovered = gate(
        score((SANKEY,), answers),
        replace(POST_ORACLE_TURN, turns_since_figure=6),
        answers=answers,
    )
    assert len(recovered.fired) == 1


def test_an_event_breakpoint_fires_k_event_from_the_prior_with_one_ref() -> None:
    topic = replace(SANKEY, alias="f1", prior=0.75)
    first_look = replace(TREEMAP, alias="f2", prior=0.60)
    rest = [
        replace(DURATION, alias=f"f{i}", prior=0.45, novelty=1.0, inputs_open=0.0)
        for i in range(3, 8)
    ]
    ctx = GateContext(mode="event", stage="post-oracle")
    outcome = gate(score((topic, first_look, *rest), None), ctx)
    assert outcome.cost == pytest.approx(-0.25)
    assert len(outcome.fired) == DEFAULT_CONSTANTS.k_event
    assert [(f.alias, f.tier) for f in outcome.fired] == [
        ("f1", "ref"),
        ("f2", "board"),
    ]
    assert outcome.fired[0].value == pytest.approx(0.75 * 0.85)


def test_a_seed_never_sends_a_chart_ref() -> None:
    ctx = GateContext(mode="seed", stage="scoping")
    outcome = gate(score(THREE, None), ctx)
    assert outcome.fired
    assert {f.tier for f in outcome.fired} == {"board"}


def test_never_two_refs_unless_the_user_asked() -> None:
    answers = _answers({"f1": "asked", "f2": "asked"}, p_none=0.05, act="asking")
    quiet = gate(score((SANKEY, TREEMAP), answers), POST_ORACLE_TURN, answers=answers)
    assert [f.tier for f in quiet.fired] == ["ref", "board"]
    asked = gate(
        score((SANKEY, TREEMAP), answers),
        replace(POST_ORACLE_TURN, user_asked=True),
        answers=answers,
    )
    assert [f.tier for f in asked.fired] == ["ref", "ref"]


def test_a_plain_turn_caps_at_k_turn() -> None:
    answers = _answers({"f1": "asked", "f2": "asked", "f3": "asked"}, p_none=0.0)
    three = (SANKEY, TREEMAP, replace(DURATION, novelty=1.0, inputs_open=0.0))
    outcome = gate(score(three, answers), POST_ORACLE_TURN, answers=answers)
    assert len(outcome.fired) == DEFAULT_CONSTANTS.k_turn


def test_a_wide_distribution_raises_the_margin_and_holds_the_figure() -> None:
    # Both answers put E[level] at 3 (supports); the wide one is unsure.
    wide = {
        "distracting": 0.1,
        "unrelated": 0.1,
        "nice to have": 0.1,
        "supports": 0.1,
        "asked": 0.6,
    }
    sure = _answers({"f1": "supports"}, p_none=0.72, act="asking")
    unsure = _answers({"f1": wide}, p_none=0.72, act="asking")
    assert score((SANKEY,), unsure)[0].expected == pytest.approx(3.0)
    # value .21 against cost .05 + delta .05: lead .11 clears the floor .05
    # but not the .126 the unsure answer's entropy asks for
    assert gate(score((SANKEY,), sure), POST_ORACLE_TURN, answers=sure).fired
    held = gate(score((SANKEY,), unsure), POST_ORACLE_TURN, answers=unsure)
    assert held.fired == ()


def test_the_reply_already_showing_plots_stops_the_gate() -> None:
    answers = _answers({"f1": "asked"}, p_none=0.0)
    ctx = replace(POST_ORACLE_TURN, reply_has_show_plots=True)
    outcome = gate(score((SANKEY,), answers), ctx, answers=answers)
    assert outcome.fired == ()
    assert outcome.skipped == "show_plots"


def test_candidates_fire_by_value_not_by_alias() -> None:
    answers = _answers({"f1": "nice to have", "f2": "asked"}, p_none=0.05, act="asking")
    outcome = gate(score((SANKEY, TREEMAP), answers), POST_ORACLE_TURN, answers=answers)
    assert [f.alias for f in outcome.fired] == ["f2", "f1"]


def test_the_countries_event_of_a_card_interview_opens_on_one_plot() -> None:
    """Replays the :8010 decision of 2026-10-27 10:23 (DE gas-import study):
    an event charges neither the act nor the question, so the nice-to-have
    plant map fires; the fleet chart, nearly as good, does not clear the
    second slot's delta, and the interview opens on one plot."""
    nice, supports, distracting = "nice to have", "supports", "distracting"
    plants = replace(SANKEY, alias="f1", novelty=1.0, inputs_open=0.0)
    fleet = replace(TREEMAP, alias="f2", novelty=1.0, inputs_open=0.0)
    answers = _answers(
        {
            "f1": {nice: 0.52, supports: 0.41, distracting: 0.07},
            "f2": {nice: 0.53, supports: 0.39, distracting: 0.08},
        },
        p_none=0.79,
        act="answering",
        asks=0.69,
    )
    ctx = GateContext(mode="event", stage="scoping", turn_index=1)
    outcome = gate(score((plants, fleet), answers), ctx, answers=answers)
    assert [(f.alias, f.tier) for f in outcome.fired] == [("f1", "ref")]
