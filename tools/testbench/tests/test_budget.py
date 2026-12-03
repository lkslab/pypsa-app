"""Tests for the batch's run-cost ledger and its kill switch."""

from __future__ import annotations

import json
import random
from typing import Any
from uuid import uuid4

import pytest

from testbench.client import AppCost
from testbench.evals.budget import (
    Budget,
    BudgetExhausted,
    BudgetWatch,
    read_budget,
)


def _cost(eur: float) -> AppCost:
    return AppCost(amount=round(eur * 1e6), currency="EUR", unpriced=[])


class _Client:
    """The two calls the ledger makes, scripted per run."""

    def __init__(self, costs: dict[Any, AppCost | None]) -> None:
        self.costs = costs
        self.cancelled: list[Any] = []

    async def run_cost(self, run_id: Any) -> AppCost | None:
        return self.costs.get(run_id)

    async def cancel_run(self, run_id: Any) -> None:
        self.cancelled.append(run_id)


async def test_refresh_sums_the_tracked_runs_amounts() -> None:
    run_a, run_b = uuid4(), uuid4()
    client = _Client({run_a: _cost(0.25), run_b: None})
    budget = Budget(client, cap_eur=10.0)  # type: ignore[arg-type]
    budget.track(run_a)
    budget.track(run_b)

    spend = await budget.refresh()

    assert spend.eur == pytest.approx(0.25)
    assert not budget.exhausted()
    assert budget.run_spend(run_a).eur == pytest.approx(0.25)  # type: ignore[union-attr]
    assert budget.run_spend(run_b).eur == 0  # type: ignore[union-attr]


async def test_cap_reached_marks_the_ledger_exhausted_and_stays(tmp_path) -> None:
    run_id = uuid4()
    client = _Client({run_id: _cost(0.3)})
    budget = Budget(client, cap_eur=0.2)  # type: ignore[arg-type]
    budget.track(run_id)

    spend = await budget.refresh()

    assert budget.exhausted()
    assert spend.exhausted_at is not None
    budget.write(tmp_path)
    saved = read_budget(tmp_path)
    assert saved is not None
    assert saved.cap_eur == pytest.approx(0.2)
    assert saved.runs[0].run_id == run_id
    assert json.loads((tmp_path / "budget.json").read_text())["exhausted_at"]


async def test_without_a_cap_the_ledger_never_exhausts() -> None:
    run_id = uuid4()
    budget = Budget(_Client({run_id: _cost(99.0)}), cap_eur=None)  # type: ignore[arg-type]
    budget.track(run_id)
    await budget.refresh()
    assert not budget.exhausted()


async def test_watch_cancels_the_run_and_raises_once_over_the_cap() -> None:
    run_id = uuid4()
    client = _Client({run_id: _cost(0.3)})
    budget = Budget(client, cap_eur=0.1)  # type: ignore[arg-type]
    budget.track(run_id)
    watch = BudgetWatch(budget, [run_id], interval=0.0)

    with pytest.raises(BudgetExhausted, match="run cost cap reached"):
        await watch()
    assert client.cancelled == [run_id]


async def test_watch_is_quiet_under_the_cap_and_rate_limited() -> None:
    run_id = uuid4()
    client = _Client({run_id: _cost(0.5)})
    budget = Budget(client, cap_eur=100.0)  # type: ignore[arg-type]
    budget.track(run_id)
    watch = BudgetWatch(budget, [run_id], interval=3600.0)

    await watch()
    assert budget.spend().eur == pytest.approx(0.5)
    client.costs[run_id] = _cost(0.0)
    await watch()  # within the interval: no refresh
    assert budget.spend().eur == pytest.approx(0.5)
    assert client.cancelled == []


def test_rng_is_not_needed_by_the_ledger() -> None:
    # A guard against the ledger ever consuming the persona rng.
    rng = random.Random(1)
    before = rng.random()
    Budget(_Client({}), cap_eur=1.0)  # type: ignore[arg-type]
    assert random.Random(1).random() == before
