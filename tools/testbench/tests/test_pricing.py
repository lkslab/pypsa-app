"""Tests for token pricing and the per-interview cost breakdown."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from testbench.client import AppCost, TokenTotals
from testbench.evals.outcome import Outcome, RunRecord
from testbench.evals.pins import Pins
from testbench.evals.pricing import (
    CostParts,
    ModelPrice,
    price_outcome,
    price_tokens,
    unpriced_local,
)

PINS = Pins(
    app_commit="abc",
    assistant_model="asst",
    sim_model="sim",
    judge_model="judge",
    testbench_version="v",
)
PRICE = ModelPrice(input=1.0, output=2.0, cache_read=0.5, cache_write=4.0)


def _outcome(**overrides: Any) -> Outcome:
    defaults: dict[str, Any] = {
        "name": "n",
        "batch": "b",
        "kind": "study",
        "key": "k",
        "assistant_model": None,
        "session_id": uuid4(),
        "project_id": uuid4(),
        "status": "complete",
        "error": None,
        "turns_used": 1,
        "wall_seconds": 1.0,
        "tokens": TokenTotals(),
        "sim_tokens": TokenTotals(),
    }
    return Outcome(**{**defaults, **overrides})


def test_price_tokens_prices_all_four_kinds_per_million() -> None:
    tokens = TokenTotals(
        input=4_000_000, output=1_000_000, cache_read=2_000_000, cache_write=500_000
    )
    # input includes both cache kinds: 1.5M plain input, 2M read, 0.5M written
    assert price_tokens(tokens, "m", {"m": PRICE}) == pytest.approx(
        1.5 * 1.0 + 2.0 + 2.0 * 0.5 + 0.5 * 4.0
    )


def test_price_tokens_never_charges_negative_plain_input() -> None:
    tokens = TokenTotals(input=1_000_000, cache_read=2_000_000)
    assert price_tokens(tokens, "m", {"m": PRICE}) == pytest.approx(2.0 * 0.5)


def test_price_tokens_without_a_price_is_none() -> None:
    assert price_tokens(TokenTotals(input=5), "m", {}) is None


def _cost(eur: float, unpriced: list[str] | None = None) -> AppCost:
    return AppCost(amount=round(eur * 1e6), currency="EUR", unpriced=unpriced or [])


def _run(cost: AppCost | None) -> RunRecord:
    return RunRecord(
        run_id=uuid4(),
        status="complete",
        verdict=None,
        wall_seconds=1,
        cost=cost,
        eur=cost.eur if cost is not None else None,
    )


def test_assistant_and_core_hours_come_from_ledger_amounts() -> None:
    outcome = _outcome(
        tokens=TokenTotals(input=1_000_000),
        sim_tokens=TokenTotals(output=1_000_000),
        judge_tokens=TokenTotals(input=2_000_000),
        assistant_cost=_cost(1.5),
        runs=[_run(_cost(0.25)), _run(_cost(0.5))],
    )
    prices = {"sim": PRICE, "judge": PRICE}
    parts = price_outcome(outcome, PINS, prices)
    assert parts.assistant == pytest.approx(1.5)
    assert parts.sim == pytest.approx(2.0)
    assert parts.judge == pytest.approx(2.0)
    assert parts.core_hours == pytest.approx(0.75)
    assert parts.total() == pytest.approx(6.25)
    assert parts.unpriced == []


def test_without_ledger_amounts_assistant_and_core_hours_are_none() -> None:
    parts = price_outcome(_outcome(runs=[_run(None)]), PINS, {})
    assert parts.assistant is None
    assert parts.core_hours is None


def test_unpriced_unions_app_names_and_missing_local_rates_once() -> None:
    outcome = _outcome(
        sim_tokens=TokenTotals(input=10),
        assistant_cost=_cost(1.0, ["gpt-x", "shared"]),
        runs=[_run(_cost(0.0, ["backend-a", "shared"])), _run(_cost(0.0, ["gpt-x"]))],
    )
    parts = price_outcome(outcome, PINS, {"judge": PRICE})
    assert parts.sim is None
    assert parts.unpriced == ["gpt-x", "shared", "backend-a", "sim"]


def test_empty_table_makes_total_none() -> None:
    parts = price_outcome(_outcome(), PINS, {})
    assert parts.total() is None
    assert CostParts().total() is None


def test_unpriced_local_covers_only_sim_and_judge() -> None:
    assert unpriced_local(PINS, {}) == ["sim", "judge"]
    same = PINS.model_copy(update={"judge_model": "sim"})
    assert unpriced_local(same, {}) == ["sim"]
    assert unpriced_local(PINS, {"sim": PRICE, "judge": PRICE}) == []


def test_a_missing_assistant_cost_marks_the_assistant_model_unpriced() -> None:
    prices = {"sim": PRICE, "judge": PRICE}
    parts = price_outcome(_outcome(assistant_model="gpt-y"), PINS, prices)
    assert parts.assistant is None
    assert parts.unpriced == ["gpt-y"]
    fallback = price_outcome(_outcome(), PINS, prices)
    assert fallback.unpriced == ["asst"]


def test_no_session_leaves_the_assistant_out_of_unpriced() -> None:
    prices = {"sim": PRICE, "judge": PRICE}
    parts = price_outcome(_outcome(session_id=None), PINS, prices)
    assert parts.unpriced == []
