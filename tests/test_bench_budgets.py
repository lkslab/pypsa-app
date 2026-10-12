"""Every benchmark case id has a budget, and no budget names a missing case."""

from __future__ import annotations

from tests.benchmarks import (
    test_chart_render,
    test_export,
    test_record_open,
    test_statistics_route,
)
from tests.benchmarks.budgets import BUDGETS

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
