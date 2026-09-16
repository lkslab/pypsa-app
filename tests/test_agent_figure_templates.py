"""The figure templates: one layout per standard chart, over the analyst's numbers."""

import json

import pytest

from pypsa_app.backend.services.agent import figure_templates as ft
from pypsa_app.backend.services.agent.figure_spec import validate_figure

MAX_BYTES = 8 * 1024 * 1024


def _valid(figure: dict) -> None:
    assert validate_figure(json.dumps(figure).encode(), max_bytes=MAX_BYTES)


# --- grouped bars ------------------------------------------------------------


def test_grouped_bars_one_series_per_scenario_in_palette_order() -> None:
    figure = ft.draw(
        "grouped_bars",
        {
            "categories": ["onwind", "solar", "CCGT"],
            "series": [
                {"name": "base", "data": [10, 20, 5]},
                {"name": "no_nuclear", "data": [12, 25, 8]},
            ],
            "unit": "GW",
        },
    )

    _valid(figure)
    option = figure["option"]
    assert option["xAxis"]["type"] == "category"
    assert option["xAxis"]["data"] == ["onwind", "solar", "CCGT"]
    assert option["yAxis"]["name"] == "GW"
    assert option["legend"]["data"] == ["base", "no_nuclear"]
    assert [s["itemStyle"]["color"] for s in option["series"]] == list(
        ft.SCENARIO_PALETTE[:2]
    )
    assert figure["height"] == 360


def test_grouped_bars_single_series_colours_bars_by_category() -> None:
    figure = ft.draw(
        "grouped_bars",
        {
            "categories": ["onwind", "solar"],
            "series": [{"name": "base", "data": [10, 20]}],
            "unit": "GW",
        },
    )

    series = figure["option"]["series"][0]
    assert series["colorBy"] == "data"
    assert series["data"] == [
        {"name": "onwind", "value": 10},
        {"name": "solar", "value": 20},
    ]
    assert "legend" not in figure["option"]


def test_grouped_bars_go_horizontal_past_eight_categories_sorted_by_first() -> None:
    categories = [f"c{i}" for i in range(12)]
    figure = ft.draw(
        "grouped_bars",
        {
            "categories": categories,
            "series": [
                {"name": "base", "data": list(range(12))},
                {"name": "alt", "data": [1] * 12},
            ],
            "unit": "GW",
        },
    )

    option = figure["option"]
    assert option["yAxis"]["type"] == "category"
    assert option["yAxis"]["inverse"] is True
    assert option["yAxis"]["data"][:3] == ["c11", "c10", "c9"]
    assert option["series"][0]["data"][:3] == [11, 10, 9]
    assert figure["height"] > 360


def test_grouped_bars_go_horizontal_for_a_long_label() -> None:
    figure = ft.draw(
        "grouped_bars",
        {
            "categories": ["hydrogen storage underground", "solar"],
            "series": [{"name": "base", "data": [1, 2]}],
            "unit": "GW",
        },
    )

    assert figure["option"]["yAxis"]["type"] == "category"


def test_grouped_bars_refuse_a_series_of_the_wrong_length() -> None:
    with pytest.raises(ft.FigureTemplateError, match="2 values for 1 categories"):
        ft.draw(
            "grouped_bars",
            {
                "categories": ["onwind"],
                "series": [{"name": "base", "data": [1, 2]}],
                "unit": "GW",
            },
        )


# --- stacked bars ------------------------------------------------------------


def test_stacked_bars_sort_categories_by_total_and_stack_every_series() -> None:
    figure = ft.draw(
        "stacked_bars",
        {
            "categories": ["DE", "FR", "PL"],
            "series": [
                {"name": "onwind", "data": [10, 30, 5]},
                {"name": "solar", "data": [20, 5, 1]},
            ],
            "unit": "GW",
        },
    )

    _valid(figure)
    option = figure["option"]
    assert option["xAxis"]["data"] == ["FR", "DE", "PL"]
    assert all(s["stack"] == "total" for s in option["series"])
    assert option["series"][0]["data"] == [30, 10, 5]


# --- energy balance ----------------------------------------------------------


def test_energy_balance_stacks_supply_above_and_withdrawal_below() -> None:
    figure = ft.draw(
        "energy_balance",
        {
            "snapshots": ["2013-01-01T00:00", "2013-01-01T01:00"],
            "supply": {"onwind": [1, 2], "solar": [0, 1]},
            "withdrawal": {"load": [1, 2]},
        },
    )

    _valid(figure)
    option = figure["option"]
    assert len(option["grid"]) == 2
    assert option["yAxis"][1]["inverse"] is True
    assert option["yAxis"][0]["name"] == "Supply (GW)"
    assert option["xAxis"][1]["position"] == "top"
    assert option["axisPointer"]["link"] == [{"xAxisIndex": "all"}]
    assert option["dataZoom"][0]["xAxisIndex"] == [0, 1]
    stacks = [(s["name"], s["stack"], s["yAxisIndex"]) for s in option["series"]]
    assert stacks == [
        ("onwind", "supply", 0),
        ("solar", "supply", 0),
        ("load", "withdrawal", 1),
    ]
    assert figure["datasets"]["balance"]["columns"] == [
        "snapshot",
        "onwind",
        "solar",
        "load",
    ]
    assert figure["height"] == 460


def test_energy_balance_without_withdrawal_is_one_grid() -> None:
    figure = ft.draw(
        "energy_balance",
        {"snapshots": ["a", "b"], "supply": {"onwind": [1, 2]}},
    )

    assert isinstance(figure["option"]["grid"], dict)
    assert figure["option"]["dataZoom"][0]["xAxisIndex"] == [0]


def test_energy_balance_refuses_too_many_snapshots() -> None:
    with pytest.raises(ft.FigureTemplateError, match="4001 snapshots is over"):
        ft.draw(
            "energy_balance",
            {"snapshots": ["x"] * 4001, "supply": {"onwind": [1] * 4001}},
        )


def test_energy_balance_refuses_a_series_of_the_wrong_length() -> None:
    with pytest.raises(ft.FigureTemplateError, match="'solar' has 1 values"):
        ft.draw(
            "energy_balance",
            {"snapshots": ["a", "b"], "supply": {"onwind": [1, 2], "solar": [1]}},
        )


# --- sankey ------------------------------------------------------------------


def test_sankey_lays_out_links_and_reserves_a_margin_for_sink_labels() -> None:
    figure = ft.draw(
        "sankey",
        {
            "links": [
                {"source": "onwind", "target": "electricity", "value": 10},
                {"source": "electricity", "target": "residential demand", "value": 9},
            ]
        },
    )

    _valid(figure)
    series = figure["option"]["series"][0]
    assert [n["name"] for n in series["data"]] == [
        "onwind",
        "electricity",
        "residential demand",
    ]
    assert series["right"] == 12 + 7 * len("residential demand")
    assert figure["option"]["tooltip"]["formatter"] == "{b}: {c} TWh"


def test_sankey_refuses_a_cycle_and_names_it() -> None:
    with pytest.raises(
        ft.FigureTemplateError, match=r"electricity -> battery -> electricity"
    ):
        ft.draw(
            "sankey",
            {
                "links": [
                    {"source": "onwind", "target": "electricity", "value": 10},
                    {"source": "electricity", "target": "battery", "value": 2},
                    {"source": "battery", "target": "electricity", "value": 1},
                ]
            },
        )


# --- capacity map ------------------------------------------------------------


def _buses() -> list[dict]:
    return [
        {
            "name": "DE",
            "lon": 10.4,
            "lat": 51.1,
            "capacity": {"onwind": 60, "solar": 80},
        },
        {"name": "FR", "lon": 2.3, "lat": 46.6, "capacity": {"nuclear": 60}},
    ]


def test_capacity_map_places_a_pie_per_bus_on_the_bundled_outline() -> None:
    figure = ft.draw("capacity_map", {"buses": _buses()})

    _valid(figure)
    option = figure["option"]
    assert option["geo"]["map"] == "study"
    assert "study" in figure["maps"]
    names = {f["properties"]["name"] for f in figure["maps"]["study"]["features"]}
    assert {"DE", "FR", "PL"} <= names
    pies = [s for s in option["series"] if s["type"] == "pie"]
    assert [p["name"] for p in pies] == ["DE", "FR"]
    assert all(p["coordinateSystem"] == "geo" for p in pies)
    assert pies[0]["center"] == [10.4, 51.1]
    assert pies[0]["radius"] > pies[1]["radius"]
    assert option["legend"]["data"] == ["onwind", "solar", "nuclear"]
    # Framed on the buses, not the whole outline.
    (west, north), (east, south) = option["geo"]["boundingCoords"]
    assert west < 2.3 < 10.4 < east
    assert south < 46.6 < 51.1 < north


def test_capacity_map_regions_replace_their_countries_and_shade_by_a_metric() -> None:
    regions = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"name": "DE"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[6, 47], [15, 47], [15, 55], [6, 55], [6, 47]]],
                },
            }
        ],
    }
    figure = ft.draw(
        "capacity_map",
        {
            "buses": _buses(),
            "regions": regions,
            "region_values": {"DE": 70.5},
            "region_label": "Average price",
            "region_unit": "EUR/MWh",
        },
    )

    _valid(figure)
    features = figure["maps"]["study"]["features"]
    de = [f for f in features if f["properties"]["name"] == "DE"]
    assert len(de) == 1
    assert de[0]["geometry"]["coordinates"][0][0] == [6, 47]
    option = figure["option"]
    assert option["series"][0]["type"] == "map"
    assert option["series"][0]["data"] == [{"name": "DE", "value": 70.5}]
    assert option["visualMap"]["seriesIndex"] == 0
    assert option["visualMap"]["text"][0] == "Average price EUR/MWh"


def test_capacity_map_without_coordinates_falls_back_to_stacked_bars() -> None:
    figure = ft.draw(
        "capacity_map",
        {"buses": [{"name": "DE", "capacity": {"onwind": 1, "solar": 2}}]},
    )

    assert "maps" not in figure
    assert [s["name"] for s in figure["option"]["series"]] == ["onwind", "solar"]
    assert figure["option"]["series"][0]["stack"] == "total"


# --- dispatch ------------------------------------------------------------------


def test_unknown_kind_and_bad_payload_are_refused_with_the_reason() -> None:
    with pytest.raises(ft.FigureTemplateError, match="unknown figure kind 'pie'"):
        ft.draw("pie", {})
    with pytest.raises(ft.FigureTemplateError, match="categories"):
        ft.draw("grouped_bars", {"series": [], "unit": "GW"})


def test_every_kind_is_dispatched() -> None:
    assert set(ft.KINDS) == set(ft._MODELS)
