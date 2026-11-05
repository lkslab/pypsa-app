"""Benchmark bookkeeping that runs in the plain suite: budgets and case coverage.

Every case id has a budget, no budget names a missing case, and every chart
source and form has a bench case.
"""

from __future__ import annotations

from pypsa_app.backend.schemas.charts import CHART_VARIANTS, MAX_NETWORKS
from pypsa_app.backend.services.charts.definition import source_of
from tests.benchmarks import (
    test_chart_render,
    test_export,
    test_map,
    test_record_open,
)
from tests.benchmarks.budgets import BUDGETS
from tests.benchmarks.chart_cases import BENCH_CASES

ALL_CASE_IDS: tuple[str, ...] = (
    *test_record_open.CASE_IDS,
    *test_export.CASE_IDS,
    *test_map.CASE_IDS,
    *test_chart_render.CASE_IDS,
)


def test_case_ids_are_unique() -> None:
    assert len(set(ALL_CASE_IDS)) == len(ALL_CASE_IDS)


def test_every_case_has_a_budget() -> None:
    assert sorted(set(ALL_CASE_IDS) - BUDGETS.keys()) == []


def test_no_budget_names_a_missing_case() -> None:
    assert sorted(BUDGETS.keys() - set(ALL_CASE_IDS)) == []


def test_budgets_are_positive() -> None:
    assert all(v > 0 for v in BUDGETS.values())


def test_every_source_and_form_is_covered() -> None:
    # attribute's heatmap form shares the attribute_time cost shape and has no
    # case of its own, since a new case would need a new budget.
    assert {(c.source, c.form) for c in BENCH_CASES} == {
        (source_of(variant), form)
        for variant in CHART_VARIANTS
        for form in variant.FORMS
    } - {("attribute", "heatmap")}


def test_case_names_are_unique() -> None:
    names = [c.name for c in BENCH_CASES]
    assert len(names) == len(set(names))


def test_max_networks_is_the_largest_k() -> None:
    assert max(test_chart_render._KS) == MAX_NETWORKS
