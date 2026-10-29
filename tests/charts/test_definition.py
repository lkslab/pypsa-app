"""Chart definitions: parsing and refusals, the cache key, titles and `spec.data`."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.services.charts.cache import cache_key
from pypsa_app.backend.services.charts.definition import FORMS, parse_definition
from pypsa_app.backend.services.charts.registry import INPUTS, render_definition
from pypsa_app.backend.services.charts.render import cache_dump, chart_lint
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.charts.titles import default_title
from tests.charts.gallery_cases import GALLERY_CASES
from tests.charts.helpers import render_spec

if TYPE_CHECKING:
    from tests.statistics.fixtures import FixtureStore

CAPACITY = {"metric": "installed_capacity", "groupby": ["carrier"]}
CLIENT_DEFINITION = (
    Path(__file__).resolve().parents[2]
    / "frontend/app/src/features/charts/definition.ts"
)


def test_the_client_lists_every_input_source_of_the_registry() -> None:
    """The client parses a directive before asking the server, and lets only
    its INPUT_SOURCES go without networks; a source the registry lists as an
    input but the client does not would fail in the report ("no networks")."""
    text = CLIENT_DEFINITION.read_text(encoding="utf-8")
    block = text.split("export const INPUT_SOURCES", 1)[1].split("= [", 1)[1]
    block = block.split("]", 1)[0]
    client = set(re.findall(r'"([a-z_]+)"', block))
    assert client == set(INPUTS)


def test_a_missing_form_defaults_per_source() -> None:
    assert parse_definition("statistics", None, CAPACITY, ["a"]).form == "bar"
    assert (
        parse_definition(
            "attribute", None, {"component": "Link", "attribute": "p"}, ["a"]
        ).form
        == "bar"
    )
    assert parse_definition("sankey", None, {}, ["a"]).form == "sankey"
    assert parse_definition("conversion_graph", None, {}, ["a"]).form == (
        "conversion_graph"
    )


def test_the_query_keeps_only_what_the_caller_set() -> None:
    definition = parse_definition("sankey", None, {"threshold": 0.05}, ["a"])
    assert definition.query == {"threshold": 0.05}


def test_an_unknown_source_names_the_known_ones() -> None:
    with pytest.raises(ChartRenderError) as raised:
        parse_definition("nope", None, {}, ["a"])
    for name in FORMS:
        assert name in raised.value.detail


def test_an_unknown_form_names_the_sources_forms() -> None:
    with pytest.raises(ChartRenderError) as raised:
        parse_definition("statistics", "pie", CAPACITY, ["a"])
    assert "'pie'" in raised.value.detail
    for form in FORMS["statistics"]:
        assert form in raised.value.detail
    with pytest.raises(ChartRenderError, match="sankey"):
        parse_definition("sankey", "bar", {}, ["a"])


def test_a_second_network_on_a_special_fails() -> None:
    with pytest.raises(ChartRenderError, match="at most 1 network"):
        parse_definition("sankey", None, {}, ["a", "b"])


def test_nine_networks_on_statistics_fail_and_eight_pass() -> None:
    nine = [f"n{i}" for i in range(9)]
    with pytest.raises(ChartRenderError, match="at most 8 network"):
        parse_definition("statistics", "bar", CAPACITY, nine)
    assert (
        parse_definition("statistics", "bar", CAPACITY, nine[:8]).networks == nine[:8]
    )


def test_no_networks_fail() -> None:
    with pytest.raises(ChartRenderError, match="at least one network"):
        parse_definition("statistics", "bar", CAPACITY, [])


def test_an_invalid_query_field_reports_loc_and_message() -> None:
    with pytest.raises(ChartRenderError) as raised:
        parse_definition("statistics", "bar", {"metric": "nope"}, ["a"])
    assert raised.value.detail.startswith(
        "invalid query for source 'statistics': metric: "
    )


def test_the_cache_key_ignores_spelled_out_defaults(tmp_path: Path) -> None:
    bare = parse_definition("sankey", None, {}, ["a"])
    explicit = parse_definition("sankey", None, {"threshold": 0.02}, ["a"])
    assert bare.query != explicit.query
    assert cache_key(cache_dump(bare), [tmp_path], ["1"]) == cache_key(
        cache_dump(explicit), [tmp_path], ["1"]
    )


def test_the_cache_key_follows_the_network_order(tmp_path: Path) -> None:
    one, two = tmp_path / "a", tmp_path / "b"
    ab = parse_definition("statistics", "bar", CAPACITY, ["a", "b"])
    ba = parse_definition("statistics", "bar", CAPACITY, ["b", "a"])
    assert cache_key(cache_dump(ab), [one, two], ["1", "1"]) != cache_key(
        cache_dump(ba), [two, one], ["1", "1"]
    )


def test_the_cache_key_follows_source_form_and_query(tmp_path: Path) -> None:
    def key(form: str, **extra: object) -> str:
        definition = parse_definition("statistics", form, {**CAPACITY, **extra}, ["a"])
        return cache_key(cache_dump(definition), [tmp_path], ["1"])

    assert key("bar") != key("stacked_bar")
    assert key("bar") != key("bar", drop_zero=False)


def test_a_facet_is_kept_and_defaults_to_none() -> None:
    assert parse_definition("statistics", "bar", CAPACITY, ["a"]).facet is None
    kept = parse_definition("statistics", "bar", CAPACITY, ["a"], "network")
    assert kept.facet == "network"


def test_a_facet_on_a_non_faceting_form_names_the_faceting_forms() -> None:
    with pytest.raises(ChartRenderError) as raised:
        parse_definition("statistics", "heatmap", CAPACITY, ["a"], "network")
    assert raised.value.detail == (
        "source 'statistics' form 'heatmap' draws no facets; facets work on "
        "statistics's forms ['bar', 'stacked_bar', 'line', 'area', 'duration_curve']"
    )


def test_a_facet_on_a_source_without_facets_is_refused() -> None:
    with pytest.raises(ChartRenderError) as raised:
        parse_definition("sankey", None, {}, ["a"], "network")
    assert raised.value.detail == "source 'sankey' draws no facets"


def test_a_value_facet_is_refused() -> None:
    with pytest.raises(ChartRenderError) as raised:
        parse_definition("statistics", "bar", CAPACITY, ["a"], "value")
    assert raised.value.detail == (
        "facet 'value' is the measured number, not a dimension to split by"
    )


@pytest.mark.parametrize("column", ["snapshot", "step"])
def test_a_time_facet_is_refused(column: str) -> None:
    with pytest.raises(ChartRenderError) as raised:
        parse_definition("statistics", "bar", CAPACITY, ["a"], column)
    assert raised.value.detail == (
        f"facet {column!r} is a time column; chart time on x instead"
    )


def test_the_cache_key_differs_with_a_facet(tmp_path: Path) -> None:
    plain = parse_definition("statistics", "bar", CAPACITY, ["a"])
    faceted = parse_definition("statistics", "bar", CAPACITY, ["a"], "network")
    assert cache_dump(faceted)["facet"] == "network"
    assert cache_key(cache_dump(plain), [tmp_path], ["1"]) != cache_key(
        cache_dump(faceted), [tmp_path], ["1"]
    )


def test_the_title_names_the_facet() -> None:
    definition = parse_definition(
        "statistics", "bar", {"metric": "optimal_capacity"}, ["a"], "bus_carrier"
    )
    assert default_title(definition) == "Optimal capacity by bus carrier"


def test_the_lint_carries_panels_facet_and_the_note(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    definition = parse_definition(
        "statistics", "stacked_bar", CAPACITY, list(f.networks), "network"
    )
    spec = render_definition(definition, f.records, f.networks)
    lint = chart_lint(spec, definition.facet)
    assert (lint.facet, lint.panels) == ("network", 2)
    assert lint.notes[-1] == (
        "2 panels by network (at most 9); each panel: x=carrier, series=None"
    )
    assert not any("panels by" in n for n in spec.notes)
    names = {s["name"] for s in spec.option["series"]}
    assert lint.series_count == len(names)

    plain = parse_definition("statistics", "bar", CAPACITY, [f.networks[0]])
    plain_lint = chart_lint(render_definition(plain, f.records[:1], f.networks[:1]))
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
    ],
)
def test_default_titles(source: str, form: str, query: dict, title: str) -> None:
    definition = parse_definition(source, form, query, ["a"])
    assert default_title(definition) == title


_DATA_COLUMNS = {
    ("statistics", "bar"): ["carrier", "value"],
    ("attribute", "bar"): ["member", "value"],
    ("attribute", "line"): ["step", "value"],
    ("attribute", "heatmap"): ["step", "member", "value"],
    ("sankey", "sankey"): ["source", "target", "value"],
    ("cost_treemap", "cost_treemap"): ["sector", "carrier", "value"],
    ("capacity_map", "capacity_map"): ["site", "carrier", "value"],
    ("conversion_graph", "conversion_graph"): [
        "source",
        "target",
        "bus_carrier",
        "sector",
    ],
    ("conversion_sankey", "conversion_sankey"): [
        "source",
        "target",
        "carrier",
        "sector",
    ],
    ("emissions", "emissions"): ["carrier", "value"],
}


@pytest.mark.parametrize(
    "case",
    [
        c
        for c in GALLERY_CASES
        if (c.source, c.form) in _DATA_COLUMNS and "multi-network" not in c.name
    ],
    ids=lambda c: c.name,
)
def test_spec_data_columns_per_source(case, stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get(case.fixture)
    spec = render_spec(case.source, case.query, f.records, f.networks, case.form)
    assert spec.data is not None
    assert spec.data.columns == _DATA_COLUMNS[(case.source, case.form)]
    assert spec.data.rows
    assert all(len(row) == len(spec.data.columns) for row in spec.data.rows)


def test_multi_network_data_carries_the_network_column(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    spec = render_spec("statistics", CAPACITY, f.records, f.networks, "bar")
    assert spec.data is not None
    assert spec.data.columns == ["network", "carrier", "value"]
