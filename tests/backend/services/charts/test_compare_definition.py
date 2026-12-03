"""The compare variant: member limits and the parser's compare rules."""

from __future__ import annotations

from typing import Any

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import CompareChart, StatisticsChart
from pypsa_app.backend.schemas.compare_rules import compare_refusals
from pypsa_app.backend.services.charts.definition import parse_definition


def _raw(
    query: dict[str, Any] | None = None,
    n: int = 2,
    **fields: Any,
) -> dict[str, Any]:
    return {
        "source": "compare",
        "networks": [f"m{i}.nc" for i in range(n)],
        "query": query or {},
        **fields,
    }


def _compare(
    query: dict[str, Any] | None = None,
    n: int = 2,
    **fields: Any,
) -> CompareChart:
    return CompareChart.model_validate(_raw(query, n, **fields))


@pytest.mark.parametrize("n", [2, 3, 12])
def test_member_counts_that_pass(n: int) -> None:
    assert parse_definition(_raw(n=n)).source == "compare"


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
        parse_definition(_raw(query, form=form, **extra))


def test_delta_refuses_horizon_facet() -> None:
    with pytest.raises(UnprocessableError, match="horizon"):
        parse_definition(_raw({}, form="delta", facet="horizon"))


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
        parse_definition(_raw({"curve": "monthly"}, form="stacked"))
    parse_definition(_raw({"curve": "monthly", "metric": "supply"}, form="lines"))


def test_direction_needs_energy_balance() -> None:
    with pytest.raises(UnprocessableError, match="direction"):
        parse_definition(_raw({"direction": "supply", "metric": "supply"}))
    parse_definition(_raw({"direction": "supply", "metric": "energy_balance"}))


def test_cost_type_needs_system_cost() -> None:
    with pytest.raises(UnprocessableError, match="cost_type"):
        parse_definition(_raw({"by": "cost_type", "metric": "supply"}))


def test_facet_equal_to_by() -> None:
    with pytest.raises(UnprocessableError, match="facet"):
        parse_definition(_raw({"by": "carrier"}, facet="carrier"))


def test_reference_must_be_a_member() -> None:
    with pytest.raises(UnprocessableError, match="reference"):
        parse_definition(_raw({"reference": "other.nc"}))
    parse_definition(_raw({"reference": "./m1.nc"}))


def test_variant_carries_its_tables() -> None:
    forms = CompareChart.FORMS
    assert {n for n, r in forms.items() if r.facets} == {"stacked", "delta"}
    assert {n for n, r in forms.items() if r.needs_time} == {"lines"}
    assert "two to twelve" in CompareChart.DESCRIPTION


@pytest.mark.parametrize("form", ["scorecard", "stacked"])
def test_dumped_definition_parses_again(form: str) -> None:
    first = parse_definition(_raw(form=form))
    parse_definition(first.model_dump(mode="json"))


# --- member labels ------------------------------------------------------------


def test_labels_name_the_members() -> None:
    from pypsa_app.backend.services.charts.render import member_label

    definition = _compare(labels={"m0.nc": "base 2030", "./m1.nc": "high"})
    assert member_label(definition, "m0.nc") == "base 2030"
    assert member_label(definition, "m1.nc") == "high"


def test_unlabelled_members_fall_back_to_record_names() -> None:
    from pypsa_app.backend.services.charts.render import member_label

    assert member_label(_compare(labels={"m0.nc": "base"}), "m1.nc") is None
    assert member_label(_compare(), "m0.nc") is None


def test_unknown_label_key_is_refused() -> None:
    with pytest.raises(UnprocessableError, match=r"other\.nc"):
        parse_definition(_raw(labels={"other.nc": "x"}))
    parse_definition(_raw(labels={"./m1.nc": "x"}))


def test_fingerprint_differs_with_labels_only() -> None:
    from pypsa_app.backend.services.boards.merge import fingerprint

    plain = _compare()
    assert fingerprint(plain) != fingerprint(_compare(labels={"m0.nc": "a"}))
    assert fingerprint(_compare(labels={"m0.nc": "a"})) != fingerprint(
        _compare(labels={"m0.nc": "b"})
    )
