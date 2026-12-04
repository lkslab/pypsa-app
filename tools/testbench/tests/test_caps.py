"""Tests for the per-batch token and EUR cap ledger."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from testbench.client import TokenTotals
from testbench.evals.caps import BatchCaps, CapSpend
from testbench.evals.outcome import Outcome
from testbench.evals.pricing import CostParts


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


def test_token_cap_sums_input_and_output_of_all_three_and_ignores_cache() -> None:
    caps = BatchCaps(token_cap=100, eur_cap=None)
    caps.add(
        _outcome(
            tokens=TokenTotals(input=10, output=20, cache_read=999, cache_write=999),
            sim_tokens=TokenTotals(input=1, output=2),
            judge_tokens=TokenTotals(input=3, output=4),
        ),
        CostParts(),
    )
    assert caps.spent() == CapSpend(tokens=40, eur=0.0)
    assert caps.crossed() is None


def test_token_cap_crossed_at_the_boundary() -> None:
    caps = BatchCaps(token_cap=10, eur_cap=None)
    caps.add(_outcome(tokens=TokenTotals(input=9)), CostParts())
    assert caps.crossed() is None
    caps.add(_outcome(tokens=TokenTotals(output=1)), CostParts())
    assert caps.crossed() == "token"


def test_eur_cap_crossed_at_the_boundary_counting_priced_parts_only() -> None:
    caps = BatchCaps(token_cap=None, eur_cap=1.0)
    caps.add(_outcome(), CostParts(assistant=0.5, sim=None))
    assert caps.crossed() is None
    caps.add(_outcome(), CostParts(judge=0.5))
    assert caps.crossed() == "EUR"
    assert caps.spent().eur == 1.0


def test_eur_cap_crosses_on_ledger_amounts_plus_local_sim_and_judge() -> None:
    caps = BatchCaps(token_cap=None, eur_cap=1.0)
    # assistant and core-hours are ledger amounts, sim and judge are priced locally
    caps.add(_outcome(), CostParts(assistant=0.4, core_hours=0.3, sim=0.2))
    assert caps.crossed() is None
    caps.add(_outcome(), CostParts(judge=0.1))
    assert caps.crossed() == "EUR"
    assert caps.spent().eur == pytest.approx(1.0)


def test_no_caps_never_cross() -> None:
    caps = BatchCaps(token_cap=None, eur_cap=None)
    caps.add(_outcome(tokens=TokenTotals(input=10**9)), CostParts(assistant=1e6))
    assert caps.crossed() is None


def test_zero_token_outcome_adds_nothing() -> None:
    caps = BatchCaps(token_cap=1, eur_cap=1.0)
    caps.add(_outcome(), CostParts())
    assert caps.spent() == CapSpend(tokens=0, eur=0.0)
    assert caps.crossed() is None
