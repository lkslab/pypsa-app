"""The compare variant: member limits and the parser's compare rules."""

from __future__ import annotations

from typing import Any

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import CompareChart, StatisticsChart
from pypsa_app.backend.services.charts.definition import (
    compare_refusals,
    parse_definition,
)


def _compare(
    query: dict[str, Any] | None = None,
    n: int = 2,
    **fields: Any,
) -> CompareChart:
    raw: dict[str, Any] = {
        "source": "compare",
        "networks": [f"m{i}.nc" for i in range(n)],
        "query": query or {},
        **fields,
    }
    return CompareChart.model_validate(raw)


@pytest.mark.parametrize("n", [2, 3, 12])
def test_member_counts_that_pass(n: int) -> None:
    assert parse_definition(_compare(n=n)).source == "compare"


@pytest.mark.parametrize("n", [1, 13])
def test_member_counts_that_fail(n: int) -> None:
    with pytest.raises(ValueError, match="networks"):
        _compare(n=n)


def test_statistics_still_refuses_nine() -> None:
    with pytest.raises(ValueError, match="networks"):
        StatisticsChart.model_validate(
            {
                "source": "statistics",
                "query": {"metric": "system_cost"},
                "networks": [f"m{i}.nc" for i in range(9)],
            }
        )


@pytest.mark.parametrize(
    ("form", "query", "rule"),
    [
        ("delta", {"relative": "share"}, "share"),
        ("stacked", {"relative": "change"}, "change"),
        ("lines", {"relative": "percent_change", "metric": "supply"}, "percent_change"),
        ("lines", {"metric": "capex"}, "STATIC"),
        ("lines", {"metric": "prices"}, "bus_carrier"),
        ("scorecard", {"relative": "share"}, "share"),
        ("lines", {"metric": "supply"}, "fold"),
        ("dots", {}, "facet"),
        ("scorecard", {}, "facet"),
    ],
)
def test_form_refusals(form: str, query: dict[str, Any], rule: str) -> None:
    extra: dict[str, Any] = {}
    if rule == "fold":
        extra["fold"] = 3
    if rule == "facet":
        extra["facet"] = "carrier"
    with pytest.raises(UnprocessableError, match=rule):
        parse_definition(_compare(query, form=form, **extra))


def test_delta_refuses_horizon_facet() -> None:
    with pytest.raises(UnprocessableError, match="horizon"):
        parse_definition(_compare({}, form="delta", facet="horizon"))


def test_prices_lines_needs_exactly_one_bus_carrier() -> None:
    for bus in (None, ["AC", "H2"]):
        query = {"metric": "prices", "bus_carrier": bus}
        refusals = compare_refusals(_compare(query))
        assert "lines" in refusals
        assert "bus_carrier" in refusals["lines"]
    one = compare_refusals(_compare({"metric": "prices", "bus_carrier": "AC"}))
    assert "lines" not in one
    one = compare_refusals(_compare({"metric": "prices", "bus_carrier": ["AC"]}))
    assert "lines" not in one


def test_compare_refusals_default_query_takes_every_form() -> None:
    refusals = compare_refusals(_compare())
    assert "lines" not in refusals
    assert "stacked" not in refusals
    assert "delta" not in refusals


def test_curve_on_wrong_form() -> None:
    with pytest.raises(UnprocessableError, match="curve"):
        parse_definition(_compare({"curve": "monthly"}, form="stacked"))
    parse_definition(_compare({"curve": "monthly", "metric": "supply"}, form="lines"))


def test_direction_needs_energy_balance() -> None:
    with pytest.raises(UnprocessableError, match="direction"):
        parse_definition(_compare({"direction": "supply", "metric": "supply"}))
    parse_definition(_compare({"direction": "supply", "metric": "energy_balance"}))


def test_cost_type_needs_system_cost() -> None:
    with pytest.raises(UnprocessableError, match="cost_type"):
        parse_definition(_compare({"by": "cost_type", "metric": "supply"}))


def test_facet_equal_to_by() -> None:
    with pytest.raises(UnprocessableError, match="facet"):
        parse_definition(_compare({"by": "carrier"}, facet="carrier"))


def test_reference_must_be_a_member() -> None:
    with pytest.raises(UnprocessableError, match="reference"):
        parse_definition(_compare({"reference": "other.nc"}))
    parse_definition(_compare({"reference": "./m1.nc"}))


def test_variant_carries_its_tables() -> None:
    forms = CompareChart.FORMS
    assert {n for n, r in forms.items() if r.facets} == {"stacked", "delta"}
    assert {n for n, r in forms.items() if r.needs_time} == {"lines"}
    assert "two to twelve" in CompareChart.DESCRIPTION


@pytest.mark.parametrize("form", ["scorecard", "stacked"])
def test_dumped_definition_parses_again(form: str) -> None:
    first = parse_definition(_compare(form=form))
    parse_definition(first.model_dump(mode="json"))
