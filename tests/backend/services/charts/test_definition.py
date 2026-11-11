"""Chart definitions: parsing and refusals, the cache key, titles, the lint and
the data kind each source draws.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, get_args

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    CHART_VARIANTS,
    MAX_NETWORKS,
    AttributeChart,
    FormRule,
    SankeyChart,
    StatisticsChart,
    TableData,
)
from pypsa_app.backend.schemas.directive import (
    chart_directive,
    parse_chart_directives,
)
from pypsa_app.backend.services.charts import cache
from pypsa_app.backend.services.charts.cache import cache_key
from pypsa_app.backend.services.charts.definition import (
    parse_definition,
    source_of,
)
from pypsa_app.backend.services.charts.registry import render_definition
from pypsa_app.backend.services.charts.render import cache_dump, chart_lint
from pypsa_app.backend.services.charts.titles import default_title
from recordstats import StatisticsParams
from tests.backend.services.charts.gallery_cases import gallery_params
from tests.backend.services.charts.helpers import render_payload
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    from pathlib import Path

    from pydantic import BaseModel

    from pypsa_app.backend.schemas.charts import ChartDefinition
    from tests.recordstats.fixtures import FixtureStore

CAPACITY = {"metric": "installed_capacity", "groupby": ["carrier"]}
SOURCES = (
    "statistics",
    "attribute",
    "sankey",
    "cost_treemap",
    "capacity_map",
    "conversion_graph",
)


def _parse(
    source: str,
    form: str | None,
    query: dict[str, Any],
    networks: list[str],
    facet: str | None = None,
) -> ChartDefinition:
    raw: dict[str, Any] = {"source": source, "query": query, "networks": networks}
    if form is not None:
        raw["form"] = form
    if facet is not None:
        raw["facet"] = facet
    return parse_definition(raw)


def test_the_variants_are_the_six_sources_in_registry_order() -> None:
    assert tuple(source_of(v) for v in CHART_VARIANTS) == SOURCES


@pytest.mark.parametrize("variant", CHART_VARIANTS, ids=source_of)
def test_the_forms_table_pins_the_form_literal(variant: type[BaseModel]) -> None:
    assert set(variant.FORMS) == set(  # type: ignore[attr-defined]
        get_args(variant.model_fields["form"].annotation)
    )
    assert all(
        isinstance(rule, FormRule)
        for rule in variant.FORMS.values()  # type: ignore[attr-defined]
    )
    assert variant.DESCRIPTION  # type: ignore[attr-defined]


def test_a_missing_form_defaults_per_variant() -> None:
    assert _parse("statistics", None, CAPACITY, ["a"]).form == "bar"
    attribute = _parse(
        "attribute", None, {"component": "Link", "attribute": "p"}, ["a"]
    )
    assert attribute.form == "bar"
    assert _parse("sankey", None, {}, ["a"]).form == "sankey"
    assert _parse("cost_treemap", None, {}, ["a"]).form == "cost_treemap"
    assert _parse("capacity_map", None, {}, ["a"]).form == "capacity_map"
    assert _parse("conversion_graph", None, {}, ["a"]).form == "conversion_graph"


def test_a_missing_query_defaults_on_the_specials() -> None:
    definition = parse_definition({"source": "sankey", "networks": ["a"]})
    assert isinstance(definition, SankeyChart)
    assert definition.query.threshold == 0.01


def test_a_validated_definition_passes_through() -> None:
    definition = StatisticsChart(
        source="statistics", query=StatisticsParams(metric="prices"), networks=["a"]
    )
    assert parse_definition(definition) is definition


def test_the_query_is_typed_and_remembers_what_the_caller_set() -> None:
    definition = _parse("sankey", None, {"threshold": 0.05}, ["a"])
    assert isinstance(definition, SankeyChart)
    assert definition.query.threshold == 0.05
    assert definition.query.model_dump(exclude_unset=True) == {"threshold": 0.05}


def test_a_dumped_statistics_definition_validates_again() -> None:
    definition = _parse("statistics", None, CAPACITY, ["a"])
    dumped = definition.model_dump(mode="json")
    assert dumped["query"]["weighting"] == "load"
    assert parse_definition(dumped) == definition


def test_an_unknown_source_names_the_six() -> None:
    with pytest.raises(UnprocessableError) as raised:
        _parse("nope", None, {}, ["a"])
    assert raised.value.detail.startswith("invalid chart definition: ")
    for name in SOURCES:
        assert name in raised.value.detail


def test_an_unknown_form_names_the_variants_forms() -> None:
    with pytest.raises(UnprocessableError) as raised:
        _parse("statistics", "pie", CAPACITY, ["a"])
    assert "statistics.form: " in raised.value.detail
    for form in StatisticsChart.FORMS:
        assert form in raised.value.detail
    with pytest.raises(UnprocessableError, match=r"sankey.form: .*'sankey'"):
        _parse("sankey", "bar", {}, ["a"])


def test_an_unknown_field_is_refused() -> None:
    with pytest.raises(UnprocessableError, match=r"statistics.kind: Extra inputs"):
        parse_definition(
            {
                "source": "statistics",
                "kind": "bar",
                "query": CAPACITY,
                "networks": ["a"],
            }
        )


@pytest.mark.parametrize(
    "variant", [v for v in CHART_VARIANTS if v is not StatisticsChart], ids=source_of
)
def test_a_second_network_on_a_one_network_variant_fails(
    variant: type[BaseModel],
) -> None:
    query = {"component": "Link", "attribute": "p"} if variant is AttributeChart else {}
    with pytest.raises(UnprocessableError, match=r"networks: .*at most 1 item"):
        _parse(source_of(variant), None, query, ["a", "b"])


def test_nine_networks_on_statistics_fail_and_eight_pass() -> None:
    nine = [f"n{i}" for i in range(MAX_NETWORKS + 1)]
    with pytest.raises(UnprocessableError, match=r"networks: .*at most 8 item"):
        _parse("statistics", "bar", CAPACITY, nine)
    assert _parse("statistics", "bar", CAPACITY, nine[:8]).networks == nine[:8]


def test_no_networks_fail() -> None:
    with pytest.raises(UnprocessableError, match=r"networks: .*at least 1 item"):
        _parse("statistics", "bar", CAPACITY, [])


def test_an_invalid_query_field_reports_loc_and_message() -> None:
    with pytest.raises(UnprocessableError) as raised:
        _parse("statistics", "bar", {"metric": "nope"}, ["a"])
    assert raised.value.detail.startswith(
        "invalid chart definition: statistics.query.metric: "
    )


def test_a_missing_statistics_query_is_refused() -> None:
    with pytest.raises(UnprocessableError, match=r"statistics.query: Field required"):
        parse_definition({"source": "statistics", "networks": ["a"]})


def test_a_bus_carrier_survives_the_directive_round_trip() -> None:
    definition = _parse(
        "capacity_map",
        None,
        {"bus_carrier": "H2", "metric": "installed_capacity"},
        ["a"],
    )
    assert definition.query.model_dump(exclude_unset=True) == {
        "bus_carrier": "H2",
        "metric": "installed_capacity",
    }
    [parsed] = parse_chart_directives(chart_directive(definition))
    again = _parse(
        parsed.attrs["source"],
        parsed.attrs.get("form"),
        json.loads(parsed.attrs["query"]),
        json.loads(parsed.attrs["networks"]),
    )
    assert again == definition


def test_the_cache_key_ignores_spelled_out_defaults(tmp_path: Path) -> None:
    bare = _parse("sankey", None, {}, ["a"])
    explicit = _parse("sankey", None, {"threshold": 0.01}, ["a"])
    assert bare.query.model_fields_set != explicit.query.model_fields_set
    assert cache_dump(bare) == cache_dump(explicit)
    assert cache_key(cache_dump(bare), [tmp_path], ["1"]) == cache_key(
        cache_dump(explicit), [tmp_path], ["1"]
    )


def test_the_cache_dump_is_the_json_dump(tmp_path: Path) -> None:
    definition = _parse("statistics", "bar", CAPACITY, ["a"], "network")
    dump = cache_dump(definition)
    assert dump["source"] == "statistics"
    assert dump["form"] == "bar"
    assert dump["facet"] == "network"
    assert dump["query"]["drop_zero"] is True
    assert dump == definition.model_dump(mode="json")


def test_the_cache_key_follows_the_network_order(tmp_path: Path) -> None:
    one, two = tmp_path / "a", tmp_path / "b"
    ab = _parse("statistics", "bar", CAPACITY, ["a", "b"])
    ba = _parse("statistics", "bar", CAPACITY, ["b", "a"])
    assert cache_key(cache_dump(ab), [one, two], ["1", "1"]) != cache_key(
        cache_dump(ba), [two, one], ["1", "1"]
    )


def test_the_cache_key_changes_with_the_engine_salt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    definition = _parse("statistics", "bar", CAPACITY, ["a"])
    before = cache_key(cache_dump(definition), [tmp_path], ["1"])
    monkeypatch.setattr(cache, "ENGINE_SALT", cache.ENGINE_SALT + "x")
    assert cache_key(cache_dump(definition), [tmp_path], ["1"]) != before


def test_the_cache_key_follows_source_form_and_query(tmp_path: Path) -> None:
    def key(form: str, **extra: object) -> str:
        definition = _parse("statistics", form, {**CAPACITY, **extra}, ["a"])
        return cache_key(cache_dump(definition), [tmp_path], ["1"])

    assert key("bar") != key("stacked_bar")
    assert key("bar") != key("bar", drop_zero=False)


def test_a_facet_is_kept_and_defaults_to_none() -> None:
    plain = _parse("statistics", "bar", CAPACITY, ["a"])
    assert isinstance(plain, StatisticsChart)
    assert plain.facet is None
    kept = _parse("statistics", "bar", CAPACITY, ["a"], "network")
    assert isinstance(kept, StatisticsChart)
    assert kept.facet == "network"


def test_a_facet_on_a_non_faceting_form_names_the_faceting_forms() -> None:
    with pytest.raises(UnprocessableError) as raised:
        _parse("statistics", "heatmap", CAPACITY, ["a"], "network")
    assert raised.value.detail == (
        "source 'statistics' form 'heatmap' draws no facets; facets work on "
        "statistics's forms ['bar', 'stacked_bar', 'line', 'area', 'duration_curve']"
    )


def test_the_facet_rules_run_on_a_validated_definition() -> None:
    definition = StatisticsChart(
        source="statistics",
        form="heatmap",
        query=StatisticsParams(metric="prices"),
        networks=["a"],
        facet="carrier",
    )
    with pytest.raises(UnprocessableError, match=r"form 'heatmap' draws no facets"):
        parse_definition(definition)


def test_a_facet_on_attribute_is_an_unknown_field() -> None:
    with pytest.raises(UnprocessableError) as raised:
        _parse(
            "attribute", None, {"component": "Link", "attribute": "p"}, ["a"], "network"
        )
    assert raised.value.detail == (
        "invalid chart definition: attribute.facet: Extra inputs are not permitted"
    )
    assert "facet" not in AttributeChart.model_fields


def test_a_facet_on_a_special_is_an_unknown_field() -> None:
    with pytest.raises(UnprocessableError, match=r"sankey.facet: Extra inputs"):
        _parse("sankey", None, {}, ["a"], "network")


def test_a_value_facet_is_refused() -> None:
    with pytest.raises(UnprocessableError) as raised:
        _parse("statistics", "bar", CAPACITY, ["a"], "value")
    assert raised.value.detail == (
        "facet 'value' is the measured number, not a dimension to split by"
    )


@pytest.mark.parametrize("column", ["snapshot", "step"])
def test_a_time_facet_is_refused(column: str) -> None:
    with pytest.raises(UnprocessableError) as raised:
        _parse("statistics", "bar", CAPACITY, ["a"], column)
    assert raised.value.detail == (
        f"facet {column!r} is a time column; chart time on x instead"
    )


def test_the_cache_key_differs_with_a_facet(tmp_path: Path) -> None:
    plain = _parse("statistics", "bar", CAPACITY, ["a"])
    faceted = _parse("statistics", "bar", CAPACITY, ["a"], "network")
    assert cache_dump(faceted)["facet"] == "network"
    assert cache_key(cache_dump(plain), [tmp_path], ["1"]) != cache_key(
        cache_dump(faceted), [tmp_path], ["1"]
    )


def test_the_title_names_the_facet() -> None:
    definition = _parse(
        "statistics", "bar", {"metric": "optimal_capacity"}, ["a"], "bus_carrier"
    )
    assert default_title(definition) == "Optimal capacity by bus carrier"


@group_of("comparison")
def test_the_lint_carries_panels_facet_and_the_note(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    definition = _parse(
        "statistics", "stacked_bar", CAPACITY, list(f.networks), "network"
    )
    payload = render_definition(definition, f.records, f.networks)
    lint = chart_lint(definition, payload)
    assert (lint.x, lint.series, lint.facet, lint.panels) == (
        "carrier",
        None,
        "network",
        2,
    )
    assert lint.notes[-1] == (
        "2 panels by network (at most 9); each panel: x=carrier, series=None"
    )
    assert not any("panels by" in n for n in payload.notes)
    assert lint.series_count == 1
    assert isinstance(payload.data, TableData)
    assert lint.points == len(payload.data.rows)
    assert lint.unit == payload.unit

    plain = _parse("statistics", "bar", CAPACITY, [f.networks[0]])
    plain_lint = chart_lint(
        plain, render_definition(plain, f.records[:1], f.networks[:1])
    )
    assert (plain_lint.facet, plain_lint.panels) == (None, 1)
    assert not any("panels by" in n for n in plain_lint.notes)


@pytest.mark.parametrize(
    ("source", "form", "query", "title"),
    [
        ("statistics", "bar", {"metric": "optimal_capacity"}, "Optimal capacity"),
        ("statistics", "duration_curve", {"metric": "prices"}, "Prices duration curve"),
        ("statistics", "heatmap", {"metric": "prices"}, "Prices heatmap"),
        ("attribute", "line", {"component": "Link", "attribute": "p0"}, "P0"),
        ("sankey", "sankey", {}, "Sankey"),
        ("capacity_map", None, {}, "Optimal capacity"),
    ],
)
def test_default_titles(source: str, form: str | None, query: dict, title: str) -> None:
    definition = _parse(source, form, query, ["a"])
    assert default_title(definition) == title


_TABLE_COLUMNS = {
    ("statistics", "bar"): ["carrier", "value"],
    ("attribute", "bar"): ["member", "value"],
    ("attribute", "line"): ["step", "value"],
    ("attribute", "heatmap"): ["step", "member", "value"],
}
_KINDS = {
    "statistics": "table",
    "attribute": "table",
    "sankey": "sankey",
    "cost_treemap": "tree",
    "conversion_graph": "graph",
    "capacity_map": "geo",
}


@pytest.mark.parametrize(
    "case", [p for p in gallery_params() if p.values[0].name.count(".") == 1]
)
def test_the_data_kind_per_source(case, stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get(case.fixture)
    payload = render_payload(case.source, case.query, f.records, f.networks, case.form)
    assert payload.data.kind == _KINDS[case.source]
    columns = _TABLE_COLUMNS.get((case.source, case.form))
    if columns is not None:
        assert isinstance(payload.data, TableData)
        assert payload.data.columns == columns
        assert payload.data.rows
        assert all(len(row) == len(columns) for row in payload.data.rows)


@group_of("comparison")
def test_multi_network_data_carries_the_network_column(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    payload = render_payload("statistics", CAPACITY, f.records, f.networks, "bar")
    assert isinstance(payload.data, TableData)
    assert payload.data.columns == ["network", "carrier", "value"]
    assert payload.data.encoding.series == "network"


_MARKS = {"mean": True, "above": [100], "below": [10]}


def test_marks_are_refused_off_the_duration_curve() -> None:
    raw = {
        "source": "statistics",
        "form": "bar",
        "query": {"metric": "installed_capacity"},
        "networks": ["a"],
        "marks": _MARKS,
    }
    with pytest.raises(UnprocessableError, match="draws no marks"):
        parse_definition(raw)


def test_marks_are_accepted_on_the_duration_curve() -> None:
    raw = {
        "source": "statistics",
        "form": "duration_curve",
        "query": {"metric": "prices", "step": "snapshot"},
        "networks": ["a"],
        "marks": _MARKS,
    }
    definition = parse_definition(raw)
    assert definition.marks.model_dump() == _MARKS  # type: ignore[union-attr]


def test_more_than_four_thresholds_are_refused() -> None:
    raw = {
        "source": "statistics",
        "form": "duration_curve",
        "query": {"metric": "prices", "step": "snapshot"},
        "networks": ["a"],
        "marks": {"above": [1, 2, 3, 4, 5]},
    }
    with pytest.raises(UnprocessableError, match=r"marks\.above"):
        parse_definition(raw)
