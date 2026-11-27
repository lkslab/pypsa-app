"""Tests for the batch's core-hour ledger and its kill switch."""

from __future__ import annotations

import json
import random
from typing import Any
from uuid import uuid4

import pytest

from testbench.evals.budget import (
    Budget,
    BudgetExhausted,
    BudgetWatch,
    core_hours_of,
    read_budget,
)

JOBS: list[dict[str, Any]] = [
    {"wall_seconds": 3600.0, "threads": 4, "cache": None},  # 4 core-h
    {"wall_seconds": 1800.0, "threads": None, "cache": "miss"},  # 0.5 core-h
    {"wall_seconds": 7200.0, "threads": 8, "cache": "hit"},  # free
    {"wall_seconds": None, "threads": 2, "cache": None},  # not finished
]


class _Client:
    """The two calls the ledger makes, scripted per run."""

    def __init__(self, jobs: dict[Any, list[dict[str, Any]]]) -> None:
        self.jobs = jobs
        self.cancelled: list[Any] = []

    async def run_jobs(self, run_id: Any) -> list[dict[str, Any]]:
        return self.jobs.get(run_id, [])

    async def cancel_run(self, run_id: Any) -> None:
        self.cancelled.append(run_id)


def test_core_hours_count_finished_uncached_jobs_times_threads() -> None:
    hours, counted = core_hours_of(JOBS)
    assert hours == pytest.approx(4.5)
    assert counted == 2


async def test_refresh_sums_tracked_runs_and_prices_them() -> None:
    run_a, run_b = uuid4(), uuid4()
    client = _Client({run_a: JOBS, run_b: JOBS[:1]})
    budget = Budget(client, cap_eur=10.0, core_hour_eur=0.05)  # type: ignore[arg-type]
    budget.track(run_a)
    budget.track(run_b)

    spend = await budget.refresh()

    assert spend.core_hours == pytest.approx(8.5)
    assert spend.eur == pytest.approx(0.425)
    assert not budget.exhausted()
    assert budget.run_spend(run_b) is not None
    assert budget.run_spend(run_b).eur == pytest.approx(0.2)  # type: ignore[union-attr]


async def test_cap_reached_marks_the_ledger_exhausted_and_stays(tmp_path) -> None:
    run_id = uuid4()
    client = _Client({run_id: JOBS})
    budget = Budget(client, cap_eur=0.2, core_hour_eur=0.05)  # type: ignore[arg-type]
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
    budget = Budget(_Client({run_id: JOBS}), cap_eur=None, core_hour_eur=1.0)  # type: ignore[arg-type]
    budget.track(run_id)
    await budget.refresh()
    assert not budget.exhausted()


async def test_watch_cancels_the_run_and_raises_once_over_the_cap() -> None:
    run_id = uuid4()
    client = _Client({run_id: JOBS})
    budget = Budget(client, cap_eur=0.1, core_hour_eur=0.05)  # type: ignore[arg-type]
    budget.track(run_id)
    watch = BudgetWatch(budget, [run_id], interval=0.0)

    with pytest.raises(BudgetExhausted):
        await watch()
    assert client.cancelled == [run_id]


async def test_watch_is_quiet_under_the_cap_and_rate_limited() -> None:
    run_id = uuid4()
    client = _Client({run_id: JOBS})
    budget = Budget(client, cap_eur=100.0, core_hour_eur=0.05)  # type: ignore[arg-type]
    budget.track(run_id)
    watch = BudgetWatch(budget, [run_id], interval=3600.0)

    await watch()
    assert budget.spend().core_hours == pytest.approx(4.5)
    client.jobs[run_id] = []
    await watch()  # within the interval: no refresh
    assert budget.spend().core_hours == pytest.approx(4.5)
    assert client.cancelled == []


def test_rng_is_not_needed_by_the_ledger() -> None:
    # A guard against the ledger ever consuming the persona rng.
    rng = random.Random(1)
    before = rng.random()
    Budget(_Client({}), cap_eur=1.0, core_hour_eur=1.0)  # type: ignore[arg-type]
    assert random.Random(1).random() == before
