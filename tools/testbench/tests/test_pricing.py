"""Tests for token pricing and the per-interview cost breakdown."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from testbench.client import TokenTotals
from testbench.evals.outcome import Outcome, RunRecord
from testbench.evals.pins import Pins
from testbench.evals.pricing import (
    CostParts,
    ModelPrice,
    price_outcome,
    price_tokens,
    unpriced_models,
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


def test_price_outcome_splits_parts_by_pinned_model() -> None:
    outcome = _outcome(
        tokens=TokenTotals(input=1_000_000),
        sim_tokens=TokenTotals(output=1_000_000),
        judge_tokens=TokenTotals(input=2_000_000),
        runs=[
            RunRecord(
                run_id=uuid4(),
                status="complete",
                verdict=None,
                wall_seconds=1,
                eur=0.25,
            )
        ],
    )
    prices = {"asst": PRICE, "sim": PRICE, "judge": PRICE}
    parts = price_outcome(outcome, PINS, prices)
    assert parts.assistant == pytest.approx(1.0)
    assert parts.sim == pytest.approx(2.0)
    assert parts.judge == pytest.approx(2.0)
    assert parts.core_hours == pytest.approx(0.25)
    assert parts.total() == pytest.approx(5.25)
    assert parts.unpriced == []


def test_unpriced_model_leaves_its_part_none_and_is_listed() -> None:
    outcome = _outcome(tokens=TokenTotals(input=10), sim_tokens=TokenTotals(input=10))
    parts = price_outcome(outcome, PINS, {"asst": PRICE})
    assert parts.assistant is not None
    assert parts.sim is None
    assert parts.judge is None
    assert parts.unpriced == ["sim", "judge"]
    assert parts.total() == parts.assistant


def test_empty_table_makes_total_none() -> None:
    parts = price_outcome(_outcome(), PINS, {})
    assert parts.total() is None
    assert CostParts().total() is None


def test_unpriced_models_lists_each_name_once() -> None:
    pins = PINS.model_copy(update={"sim_model": "asst"})
    assert unpriced_models(pins, {"judge": PRICE}) == ["asst"]
    assert unpriced_models(PINS, {"asst": PRICE, "sim": PRICE, "judge": PRICE}) == []
