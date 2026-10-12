"""Benchmark bookkeeping that runs in the plain suite: budgets and case coverage.

Every case id has a budget, no budget names a missing case, and every chart
recipe and statistics kind has a bench case.
"""

from __future__ import annotations

from typing import get_args

from agent_contract.statistics import MAX_NETWORKS
from pypsa_app.backend.services.charts.recipes.statistics import Kind
from pypsa_app.backend.services.charts.registry import RECIPES
from tests.benchmarks import (
    test_chart_render,
    test_export,
    test_record_open,
    test_statistics_route,
)
from tests.benchmarks.budgets import BUDGETS
from tests.benchmarks.chart_cases import BENCH_CASES

ALL_CASE_IDS: tuple[str, ...] = (
    *test_record_open.CASE_IDS,
    *test_export.CASE_IDS,
    *test_chart_render.CASE_IDS,
    *test_statistics_route.CASE_IDS,
)


def test_case_ids_are_unique() -> None:
    assert len(set(ALL_CASE_IDS)) == len(ALL_CASE_IDS)


def test_every_case_has_a_budget() -> None:
    assert sorted(set(ALL_CASE_IDS) - BUDGETS.keys()) == []


def test_no_budget_names_a_missing_case() -> None:
    assert sorted(BUDGETS.keys() - set(ALL_CASE_IDS)) == []


def test_budgets_are_positive() -> None:
    assert all(v > 0 for v in BUDGETS.values())


def test_every_recipe_and_kind_is_covered() -> None:
    assert {c.recipe for c in BENCH_CASES} == set(RECIPES)
    kinds = {
        c.params["kind"]
        for c in BENCH_CASES
        if c.recipe == "statistics" and "kind" in c.params
    }
    assert kinds == set(get_args(Kind))


def test_case_names_are_unique() -> None:
    names = [c.name for c in BENCH_CASES]
    assert len(names) == len(set(names))


def test_max_networks_is_the_largest_k() -> None:
    assert max(test_chart_render._KS) == MAX_NETWORKS
