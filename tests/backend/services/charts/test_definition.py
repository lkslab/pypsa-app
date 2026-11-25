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
    FILE_VARIANTS,
    MAX_NETWORKS,
    AttributeChart,
    ChartPayload,
    CompareChart,
    DispatchData,
    FormRule,
    GeometryData,
    GridData,
    SankeyChart,
    StatisticsChart,
    TableData,
    is_file_bound,
)
from pypsa_app.backend.schemas.directive import (
    chart_directive,
    parse_chart_directives,
)
from pypsa_app.backend.services.charts import cache
from pypsa_app.backend.services.charts.cache import cache_key
from pypsa_app.backend.services.charts.definition import (
    bound_files,
    parse_definition,
    source_of,
)
from pypsa_app.backend.services.charts.registry import render_definition
from pypsa_app.backend.services.charts.render import (
    cache_dump,
    chart_lint,
    chart_response,
)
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
    "compare",
    "attribute",
    "dispatch",
    "sankey",
    "cost_treemap",
    "capacity_map",
    "conversion_graph",
    "grid",
    "geometry",
    "table",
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


def test_the_variants_are_the_eleven_sources_in_registry_order() -> None:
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
    assert _parse("compare", None, {}, ["a", "b"]).form == "stacked"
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
    "variant",
    [
        v
        for v in CHART_VARIANTS
        if v not in (StatisticsChart, CompareChart) and v not in FILE_VARIANTS
    ],
    ids=source_of,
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


@group_of("comparison")
def test_the_compare_lint_counts_facet_panels(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("comparison")
    definition = _parse(
        "compare",
        "stacked",
        {"metric": "optimal_capacity"},
        list(f.networks),
        "carrier",
    )
    payload = render_definition(definition, f.records, f.networks)
    lint = chart_lint(definition, payload)
    assert isinstance(payload.data, TableData)
    assert lint.facet == "carrier"
    assert lint.panels == len(
        {row[payload.data.columns.index("carrier")] for row in payload.data.rows}
    )
    assert lint.panels > 1
    assert f"{lint.panels} panels by carrier" in lint.notes[-1]


@pytest.mark.parametrize(
    ("source", "form", "query", "title"),
    [
        ("statistics", "bar", {"metric": "optimal_capacity"}, "Optimal capacity"),
        ("statistics", "duration_curve", {"metric": "prices"}, "Prices duration curve"),
        ("statistics", "heatmap", {"metric": "prices"}, "Prices heatmap"),
        ("attribute", "line", {"component": "Link", "attribute": "p0"}, "P0"),
        ("dispatch", "storage", {"carrier": "battery"}, "Battery dispatch"),
        ("dispatch", "generator", {}, "Dispatch"),
        ("sankey", "sankey", {}, "Sankey"),
        ("capacity_map", None, {}, "Optimal capacity"),
        ("compare", "stacked", {"metric": "system_cost"}, "System cost"),
        ("compare", "delta", {"metric": "system_cost"}, "System cost change"),
        ("compare", "scorecard", {}, "Headline indicators"),
        (
            "compare",
            "lines",
            {"metric": "prices", "bus_carrier": "AC"},
            "Prices duration curve",
        ),
        (
            "compare",
            "lines",
            {"metric": "prices", "bus_carrier": "AC", "curve": "monthly"},
            "Prices by month",
        ),
    ],
)
def test_default_titles(source: str, form: str | None, query: dict, title: str) -> None:
    definition = _parse(
        source, form, query, ["a", "b"] if source == "compare" else ["a"]
    )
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
    "compare": "table",
    "dispatch": "dispatch",
}


@pytest.mark.parametrize(
    "case",
    [
        p
        for p in gallery_params()
        if p.values[0].name.count(".") == 1 and p.values[0].fixture is not None
    ],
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


GRID = {
    "source": "grid",
    "files": ["inputs/era5.nc"],
    "query": {"variable": "t2m", "x": "lon", "y": "lat"},
}
GEOMETRY = {
    "source": "geometry",
    "files": ["inputs/regions.geojson", "inputs/costs.csv"],
    "query": {
        "value": "cost",
        "join": {"file": "inputs/costs.csv", "on": "name", "value": "cost"},
    },
}
TABLE = {
    "source": "table",
    "files": ["inputs/costs.csv"],
    "query": {"variable": "cost", "x": "technology"},
}


def _bad(raw: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return {**raw, **changes}


@pytest.mark.parametrize(
    ("raw", "form"),
    [(GRID, "cells"), (GEOMETRY, "choropleth"), (TABLE, "bar")],
    ids=["grid", "geometry", "table"],
)
def test_a_file_bound_mapping_parses(raw: dict[str, Any], form: str) -> None:
    definition = parse_definition(raw)
    assert is_file_bound(definition)
    assert type(definition) in FILE_VARIANTS
    assert definition.form == form
    assert not is_file_bound(_parse("sankey", None, {}, ["a"]))


def test_networks_on_a_file_variant_are_refused() -> None:
    with pytest.raises(UnprocessableError, match="networks"):
        parse_definition(_bad(GRID, networks=["a"]))


def test_a_join_that_is_not_the_second_file_is_a_422() -> None:
    query = {
        **GEOMETRY["query"],
        "join": {"file": "other.csv", "on": "n", "value": "v"},
    }
    with pytest.raises(UnprocessableError, match="join"):
        parse_definition(_bad(GEOMETRY, query=query))


def test_a_second_file_without_a_join_is_a_422() -> None:
    with pytest.raises(UnprocessableError, match="join"):
        parse_definition(_bad(GEOMETRY, query={"value": "cost"}))


def test_duplicate_files_are_a_422() -> None:
    files = ["inputs/a.geojson", "./inputs/a.geojson"]
    query = {"join": {"file": files[1], "on": "n", "value": "v"}}
    with pytest.raises(UnprocessableError, match="duplicate"):
        parse_definition(_bad(GEOMETRY, files=files, query=query))


@pytest.mark.parametrize("path", ["/etc/passwd", "../x.nc", "a/../../x.nc"])
def test_an_absolute_or_escaping_path_is_a_422(path: str) -> None:
    with pytest.raises(UnprocessableError, match="project-relative"):
        parse_definition(_bad(GRID, files=[path]))
    window = {**GRID["query"], "window": {"file": path}}
    with pytest.raises(UnprocessableError, match="project-relative"):
        parse_definition(_bad(GRID, query=window))


def test_a_category_needs_the_points_form() -> None:
    query = {"category": "kind"}
    raw = {"source": "geometry", "files": ["a.geojson"], "query": query}
    with pytest.raises(UnprocessableError, match="category"):
        parse_definition(raw)
    assert parse_definition(_bad(raw, form="points")).form == "points"


@pytest.mark.parametrize("bands", [1, 13])
def test_bands_outside_two_to_twelve_are_a_422(bands: int) -> None:
    query = {**GRID["query"], "bands": bands}
    with pytest.raises(UnprocessableError, match="bands"):
        parse_definition(_bad(GRID, query=query))
    query["bands"] = [0.0, 1.0]
    assert parse_definition(_bad(GRID, query=query))


def test_a_table_facet_follows_the_form_rules() -> None:
    assert parse_definition(_bad(TABLE, facet="region")).facet == "region"
    with pytest.raises(UnprocessableError, match="draws no facets"):
        parse_definition(_bad(TABLE, form="heatmap", facet="region"))


def test_bound_files_add_the_window_file_once() -> None:
    query = {**GRID["query"], "window": {"file": "./inputs/era5.nc"}}
    assert bound_files(parse_definition(_bad(GRID, query=query))) == ["inputs/era5.nc"]
    window = {"file": "inputs/eu.geojson", "property": "id", "values": ["DE"]}
    query = {**GRID["query"], "window": window}
    definition = parse_definition(_bad(GRID, query=query))
    assert bound_files(definition) == ["inputs/era5.nc", "inputs/eu.geojson"]
    assert bound_files(parse_definition(GEOMETRY)) == [
        "inputs/regions.geojson",
        "inputs/costs.csv",
    ]
    assert bound_files(_parse("sankey", None, {}, ["a"])) == []


def test_the_lint_counts_grid_cells_and_geometry_features() -> None:
    grid = GridData(
        x=[0.0, 1.0],
        y=[0.0, 1.0],
        values=[[1.0, None], [2.0, 3.0]],
        name="t2m",
        factor=1,
        bbox=(0, 0, 1, 1),
    )
    lint = chart_lint(parse_definition(GRID), ChartPayload(data=grid, unit="K"))
    assert (lint.series_count, lint.points, lint.unit) == (1, 3, "K")

    def feature(kind: str) -> dict[str, Any]:
        return {"type": "Feature", "geometry": None, "properties": {"kind": kind}}

    geometry = GeometryData(
        geometry="point",
        features=[feature("a"), feature("b"), feature("a")],
        category="kind",
        name="sites",
        key="k",
        bbox=(0, 0, 1, 1),
    )
    raw = {"source": "geometry", "form": "points", "files": ["a.geojson"]}
    definition = parse_definition({**raw, "query": {"category": "kind"}})
    lint = chart_lint(definition, ChartPayload(data=geometry))
    assert (lint.series_count, lint.points) == (2, 3)
    plain = geometry.model_copy(update={"category": None})
    lint = chart_lint(definition, ChartPayload(data=plain))
    assert (lint.series_count, lint.points) == (1, 3)
    bare = geometry.model_copy(
        update={"features": [{"type": "Feature", "geometry": None, "properties": None}]}
    )
    lint = chart_lint(definition, ChartPayload(data=bare))
    assert (lint.series_count, lint.points) == (1, 1)


@pytest.mark.parametrize("raw", [GRID, GEOMETRY, TABLE])
def test_an_empty_file_path_is_refused(raw: dict[str, Any]) -> None:
    with pytest.raises(UnprocessableError):
        parse_definition(_bad(raw, files=[""]))


def test_the_title_falls_back_from_query_to_payload_to_default() -> None:
    grid = GridData(
        x=[0.0], y=[0.0], values=[[1.0]], name="t2m", factor=1, bbox=(0, 0, 1, 1)
    )
    titled = {**GRID["query"], "title": "Query title", "credit": "ERA5"}
    definition = parse_definition(_bad(GRID, query=titled))
    response = chart_response(definition, ChartPayload(data=grid, title="Payload"), [])
    assert (response.title, response.credit) == ("Query title", "ERA5")

    definition = parse_definition(GRID)
    response = chart_response(definition, ChartPayload(data=grid, title="Payload"), [])
    assert (response.title, response.credit) == ("Payload", None)

    response = chart_response(definition, ChartPayload(data=grid), [])
    assert response.title == default_title(definition) == "T2m"


def test_window_with_only_property_or_values_is_refused() -> None:
    for half in ({"property": "id"}, {"values": ["DE"]}):
        window = {"file": "inputs/eu.geojson", **half}
        with pytest.raises(UnprocessableError):
            parse_definition(_bad(GRID, query={**GRID["query"], "window": window}))


def _dispatch(form: str, **query: Any) -> dict[str, Any]:
    return {
        "source": "dispatch",
        "form": form,
        "query": query,
        "networks": ["a"],
    }


def test_a_storage_dispatch_parses_with_defaults() -> None:
    definition = parse_definition(
        {k: v for k, v in _dispatch("storage").items() if k != "form"}
    )
    assert definition.form == "storage"
    assert definition.query.carrier is None
    assert definition.query.window is None
    assert definition.query.layout is None
    assert all(rule.needs_time for rule in definition.FORMS.values())


def test_layout_on_the_generator_form_is_refused() -> None:
    with pytest.raises(UnprocessableError) as err:
        parse_definition(_dispatch("generator", layout="single"))
    assert str(err.value) == (
        "form 'generator' takes no layout; layout works on the forms ['storage']"
    )
    assert parse_definition(_dispatch("storage", layout="single")).query.layout


def test_dispatch_takes_one_network_and_known_query_keys() -> None:
    with pytest.raises(UnprocessableError):
        parse_definition({**_dispatch("storage"), "networks": ["a", "b"]})
    with pytest.raises(UnprocessableError):
        parse_definition(_dispatch("storage", period="2030"))


@pytest.mark.parametrize(
    ("form", "layout", "series", "panels"),
    [
        ("storage", None, "power, state of charge", 2),
        ("storage", "stacked", "power, state of charge", 2),
        ("storage", "single", "power, state of charge", 1),
        ("generator", None, "output", 1),
    ],
)
def test_the_dispatch_lint(
    form: str, layout: str | None, series: str, panels: int
) -> None:
    query = {} if layout is None else {"layout": layout}
    definition = parse_definition(_dispatch(form, **query))
    data = DispatchData(
        form=form,  # type: ignore[arg-type]
        layout=layout or "stacked",  # type: ignore[arg-type]
        carrier="battery",
        snapshots=["2030-01-01T00:00:00", "2030-01-01T01:00:00", "2030-01-01T02:00:00"],
        discharge=[1.0, None, 0.0],
        charge=[0.0, -1.0, None],
        output=[1.0, 2.0, 3.0],
        state_of_charge=None,
        power_capacity=None,
        energy_capacity=None,
        power_unit="MW",
        energy_unit=None,
    )
    lint = chart_lint(definition, ChartPayload(data=data, unit="MW"))
    assert lint.series == series
    assert lint.series_count == len(series.split(", "))
    assert lint.points == 3
    assert lint.panels == panels
