"""The figure templates: one layout per standard chart, over the analyst's numbers."""

import json
from typing import Any

import pytest

from pypsa_app.backend.services.agent import figure_templates as ft
from pypsa_app.backend.services.figures.spec import validate_figure

MAX_BYTES = 8 * 1024 * 1024


def _valid(figure: dict) -> None:
    assert validate_figure(json.dumps(figure).encode(), max_bytes=MAX_BYTES)


# --- house legend ------------------------------------------------------------


def test_the_house_legend_sits_below_the_chart_and_never_pages() -> None:
    figure = ft.draw(
        "stacked_bars",
        {
            "categories": ["DE", "FR"],
            "series": [{"name": c, "data": [1, 2]} for c in ["onwind", "solar"]],
            "unit": "GW",
        },
    )
    legend = figure["option"]["legend"]
    assert legend["bottom"] == 0
    assert "top" not in legend
    assert legend["type"] == "plain"
    # The template reserves no legend room: the client lays the rows out.
    assert figure["option"]["grid"]["top"] == 24


def test_cost_breakdown_refuses_a_dominant_other() -> None:
    with pytest.raises(ft.FigureTemplateError, match="'other carriers' carries 60%"):
        ft.draw(
            "cost_breakdown",
            {
                "scenarios": ["base"],
                "components": [
                    {"name": "gas", "data": [30]},
                    {"name": "onwind", "data": [10]},
                    {"name": "other carriers", "data": [60]},
                ],
            },
        )


def test_cost_breakdown_accepts_a_small_other() -> None:
    figure = ft.draw(
        "cost_breakdown",
        {
            "scenarios": ["base"],
            "components": [
                {"name": "gas", "data": [30]},
                {"name": "onwind", "data": [10]},
                {"name": "other", "data": [2]},
            ],
        },
    )
    assert [s["name"] for s in figure["option"]["series"]] == ["gas", "onwind", "other"]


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


def test_grouped_bars_colour_by_category_shades_the_series() -> None:
    figure = ft.draw(
        "grouped_bars",
        {
            "categories": ["onwind", "solar"],
            "series": [
                {"name": "brownfield", "data": [10, 20]},
                {"name": "model investment", "data": [12, 25]},
            ],
            "unit": "GW",
            "colour_by": "category",
        },
    )

    _valid(figure)
    option = figure["option"]
    for series in option["series"]:
        assert series["colorBy"] == "data"
        assert [d["name"] for d in series["data"]] == ["onwind", "solar"]
        assert "color" not in series["itemStyle"]
    assert [s["itemStyle"]["opacity"] for s in option["series"]] == [1.0, 0.35]
    swatches = option["legend"]["data"]
    assert [s["name"] for s in swatches] == ["brownfield", "model investment"]
    assert [s["itemStyle"]["opacity"] for s in swatches] == [1.0, 0.35]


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
        "supply:onwind",
        "supply:solar",
        "withdrawal:load",
    ]
    assert [s["encode"]["y"] for s in option["series"]] == [
        "supply:onwind",
        "supply:solar",
        "withdrawal:load",
    ]
    assert option["legend"]["data"] == ["onwind", "solar", "load"]
    assert figure["height"] == 460


def test_energy_balance_grids_are_pixel_rects_that_survive_a_legend_lift() -> None:
    """The report grows the card for a wrapped legend and lifts the lower
    grid's `bottom` by the same amount: pixel rects keep their height under
    that, a percentage split would hand the lift to the lower grid."""
    figure = ft.draw(
        "energy_balance",
        {
            "snapshots": ["a", "b"],
            "supply": {"onwind": [1, 2]},
            "withdrawal": {"load": [1, 2]},
        },
    )

    top, low = figure["option"]["grid"]
    assert isinstance(top["top"], int)
    assert isinstance(top["height"], int)
    assert isinstance(low["top"], int)
    assert isinstance(low["bottom"], int)
    assert "bottom" not in top
    assert "%" not in str(top)
    assert "%" not in str(low)
    assert low["top"] > top["top"] + top["height"]
    # The lower grid's own height, and the room the slider and legend keep.
    assert figure["height"] - low["top"] - low["bottom"] == top["height"]
    assert low["bottom"] > figure["option"]["dataZoom"][0]["bottom"]


def test_energy_balance_leaves_slivers_out_of_the_chart_and_legend() -> None:
    drawn = ft.draw_with_notes(
        "energy_balance",
        {
            "snapshots": ["a", "b"],
            "supply": {"onwind": [100, 100], "solar": [50, 50], "CCGT": [0, 0.1]},
            "withdrawal": {"load": [150, 150], "DAC": [0, 0]},
        },
    )

    option = drawn.figure["option"]
    assert [s["name"] for s in option["series"]] == ["onwind", "solar", "load"]
    assert option["legend"]["data"] == ["onwind", "solar", "load"]
    assert drawn.figure["datasets"]["balance"]["columns"] == [
        "snapshot",
        "supply:onwind",
        "supply:solar",
        "withdrawal:load",
    ]
    assert drawn.notes == [
        "left out under 0.5% of supply: CCGT",
        "left out under 0.5% of withdrawal: DAC",
    ]


def test_energy_balance_draws_a_storage_carrier_on_both_sides() -> None:
    figure = ft.draw(
        "energy_balance",
        {
            "snapshots": ["a", "b"],
            "supply": {"onwind": [3, 3], "PHS": [1, 0]},
            "withdrawal": {"load": [3, 2], "PHS": [0, 1]},
        },
    )

    option = figure["option"]
    columns = figure["datasets"]["balance"]["columns"]
    assert columns == [
        "snapshot",
        "supply:onwind",
        "supply:PHS",
        "withdrawal:load",
        "withdrawal:PHS",
    ]
    assert len(set(columns)) == len(columns)
    phs = [s for s in option["series"] if s["name"] == "PHS"]
    assert [(s["stack"], s["encode"]["y"]) for s in phs] == [
        ("supply", "supply:PHS"),
        ("withdrawal", "withdrawal:PHS"),
    ]
    assert option["legend"]["data"] == ["onwind", "PHS", "load"]


def test_energy_balance_refuses_an_all_zero_supply() -> None:
    with pytest.raises(ft.FigureTemplateError, match="every supply area is zero"):
        ft.draw(
            "energy_balance",
            {"snapshots": ["a", "b"], "supply": {"onwind": [0, 0]}},
        )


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


def test_sankey_hides_the_label_of_a_node_too_thin_to_carry_one() -> None:
    figure = ft.draw(
        "sankey",
        {
            "links": [
                {"source": "onwind", "target": "electricity", "value": 1000},
                {"source": "sewage sludge", "target": "electricity", "value": 0.1},
                {"source": "electricity", "target": "residential demand", "value": 999},
                {"source": "electricity", "target": "a wisp of demand", "value": 0.1},
            ]
        },
    )

    _valid(figure)
    labelled = {
        n["name"]: n.get("label", {}).get("show", True)
        for n in figure["option"]["series"][0]["data"]
        if not n["name"].startswith("\u200b")
    }
    assert labelled == {
        "onwind": True,
        "sewage sludge": False,
        "electricity": True,
        "residential demand": True,
        "a wisp of demand": False,
    }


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


SPACER = "\u200b"


def _nine_nodes() -> dict:
    triples = [
        ("onwind", "electricity", 310.0),
        ("solar", "electricity", 190.0),
        ("nuclear", "electricity", 120.0),
        ("CCGT", "electricity", 80.0),
        ("battery discharging", "electricity", 34.0),
        ("electricity", "demand", 660.0),
        ("electricity", "losses", 34.0),
        ("electricity", "battery charging", 40.0),
    ]
    return {"links": [{"source": s, "target": t, "value": v} for s, t, v in triples]}


def test_sankey_owns_the_columns_and_justifies_them_with_spacers() -> None:
    figure = ft.draw("sankey", _nine_nodes())

    _valid(figure)
    series = figure["option"]["series"][0]
    assert series["layoutIterations"] == 0
    columns: dict[int, list[str]] = {}
    for item in series["data"]:
        columns.setdefault(item["depth"], []).append(item["name"])
    # Every column fills the widest one's slot count.
    assert [len(columns[c]) for c in sorted(columns)] == [5, 5, 5]
    # Sources in data order, the store's discharging half last.
    assert columns[0] == ["onwind", "solar", "nuclear", "CCGT", "battery discharging"]
    # A lone bus node is centred between its spacers.
    assert columns[1] == [
        f"{SPACER}1.0",
        f"{SPACER}1.1",
        "electricity",
        f"{SPACER}1.2",
        f"{SPACER}1.3",
    ]
    # Sinks: regular, then the leak, then the charging half, spacers between.
    assert columns[2] == [
        "demand",
        f"{SPACER}2.0",
        "losses",
        f"{SPACER}2.1",
        "battery charging",
    ]
    spacers = [i for i in series["data"] if i["name"].startswith(SPACER)]
    assert len(spacers) == 6
    for spacer in spacers:
        assert spacer["value"] == 0
        assert spacer["label"] == {"show": False}
        assert spacer["itemStyle"] == {"opacity": 0}
        assert spacer["tooltip"] == {"show": False}
    linked = {link["source"] for link in series["links"]}
    linked |= {link["target"] for link in series["links"]}
    assert not any(name.startswith(SPACER) for name in linked)


def test_sankey_seats_a_source_beside_its_nearest_target() -> None:
    figure = ft.draw(
        "sankey",
        {
            "links": [
                {"source": "biogas", "target": "biogas to gas", "value": 2},
                {"source": "biogas to gas", "target": "gas", "value": 2},
                {"source": "gas supply", "target": "gas", "value": 10},
                {"source": "gas", "target": "CCGT", "value": 12},
                {"source": "CCGT", "target": "electricity", "value": 6},
            ]
        },
    )

    depth = {
        item["name"]: item["depth"]
        for item in figure["option"]["series"][0]["data"]
        if not item["name"].startswith(SPACER)
    }
    # The fossil supply sits beside the upgrader, not two columns left of
    # the gas bus with its ribbon jumping the column between.
    assert depth == {
        "biogas": 0,
        "biogas to gas": 1,
        "gas supply": 1,
        "gas": 2,
        "CCGT": 3,
        "electricity": 4,
    }


def test_sankey_refusal_carries_the_sankey_guidance_once() -> None:
    with pytest.raises(ft.FigureTemplateError) as info:
        ft.draw_with_notes(
            "sankey",
            {
                "links": [
                    {"source": "a", "target": "b", "value": 1},
                    {"source": "b", "target": "a", "value": 1},
                ]
            },
        )

    detail = str(info.value.detail)
    assert "the flows form a cycle" in detail
    assert detail.count("Sankey guidance") == 1
    assert detail.rstrip().endswith("the network does not hold.")


def test_sankey_puts_a_leak_sink_right_after_its_sources() -> None:
    figure = ft.draw(
        "sankey",
        {
            "links": [
                {"source": "onwind", "target": "electricity", "value": 10},
                {"source": "onwind", "target": "curtailment", "value": 2},
                {"source": "electricity", "target": "low voltage", "value": 8},
                {"source": "low voltage", "target": "demand", "value": 8},
            ]
        },
    )

    depth = {
        item["name"]: item["depth"]
        for item in figure["option"]["series"][0]["data"]
        if not item["name"].startswith(SPACER)
    }
    # The longest path decides a column; a plain sink goes to the last one.
    assert depth == {
        "onwind": 0,
        "electricity": 1,
        "low voltage": 2,
        "demand": 3,
        "curtailment": 1,
    }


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


# --- line charts ---------------------------------------------------------------


def test_emission_pathways_leave_the_today_dot_dashed_and_named() -> None:
    figure = ft.draw(
        "emission_pathways",
        {
            "region": "Germany",
            "history": {
                "name": "h",
                "years": [1990, 2000, 2024],
                "data": [1050, 900, 600],
            },
            "projections": [
                {"name": "Current measures", "years": [2030, 2050], "data": [500, 300]},
                {
                    "name": "Net zero 2045",
                    "years": [2030, 2045, 2050],
                    "data": [400, 0, 0],
                },
            ],
        },
    )

    _valid(figure)
    option = figure["option"]
    assert option["title"]["text"] == "Germany"
    assert option["xAxis"] == {
        "type": "category",
        "boundaryGap": False,
        "axisLabel": {"interval": 9},
        "axisTick": {"interval": 9, "alignWithLabel": True},
        "splitLine": {"show": False},
    }
    assert option["yAxis"]["min"] == 0
    assert option["yAxis"]["name"] == "MtCO2"
    assert option["grid"]["right"] == 130
    history, current, net_zero = option["series"]
    assert history["lineStyle"] == {"color": "#6b7280", "width": 2.5}
    assert history["markPoint"]["data"] == [
        {"coord": ["2024", 600.0], "value": "2024: 600 MtCO2"}
    ]
    assert history["markPoint"]["label"]["position"] == "top"
    assert history["markLine"]["data"] == [{"yAxis": 1050.0}]
    assert history["markLine"]["label"]["formatter"] == "1990 level"
    areas = history["markArea"]["data"]
    assert areas[0][0]["name"] == "Historical data"
    assert areas[0][0]["itemStyle"]["opacity"] == 0
    assert areas[1][0]["name"] == "Projections"
    assert (areas[1][0]["xAxis"], areas[1][1]["xAxis"]) == ("2024", "2050")
    assert current["lineStyle"] == {
        "color": ft.SCENARIO_PALETTE[0],
        "width": 2,
        "type": "dashed",
    }
    assert current["itemStyle"]["color"] == ft.SCENARIO_PALETTE[0]
    assert current["endLabel"]["formatter"] == "{a}"
    assert net_zero["lineStyle"]["color"] == ft.SCENARIO_PALETTE[1]
    assert all(s["connectNulls"] is True for s in option["series"])
    # One row per calendar year; every projection starts at the today
    # point, and a year only one pathway has leaves the other a null the
    # line runs across.
    dataset = figure["datasets"]["pathways"]
    assert dataset["columns"] == [
        "year",
        "History",
        "Current measures",
        "Net zero 2045",
    ]
    rows = dataset["rows"]
    assert len(rows) == 61
    assert rows[0] == ["1990", 1050.0, None, None]
    assert rows[1] == ["1991", None, None, None]
    assert rows[34] == ["2024", 600.0, 600.0, 600.0]
    assert rows[40] == ["2030", None, 500.0, 400.0]
    assert rows[55] == ["2045", None, None, 0.0]
    assert rows[60] == ["2050", None, 300.0, 0.0]
    assert figure["height"] == 360


def test_emission_pathways_without_projections_or_region_keep_the_plain_margins() -> (
    None
):
    figure = ft.draw(
        "emission_pathways",
        {"history": {"name": "h", "years": [2000, 2010, 2024], "data": [3, 2, 1]}},
    )

    option = figure["option"]
    assert "title" not in option
    assert option["grid"]["right"] == 24
    assert len(figure["datasets"]["pathways"]["rows"]) == 25
    assert option["xAxis"]["axisLabel"]["interval"] == 4
    assert len(option["series"]) == 1


def test_emission_pathways_label_a_rising_history_below_the_dot() -> None:
    figure = ft.draw(
        "emission_pathways",
        {"history": {"name": "h", "years": [2000, 2014, 2024], "data": [1, 2, 3]}},
    )

    mark = figure["option"]["series"][0]["markPoint"]
    assert mark["label"]["position"] == "bottom"


def test_emission_pathways_refuse_a_projection_that_starts_in_the_data() -> None:
    history = {"name": "h", "years": [1990, 2024], "data": [2, 1]}
    with pytest.raises(ft.FigureTemplateError, match="starts in 2020, not after"):
        ft.draw(
            "emission_pathways",
            {
                "history": history,
                "projections": [{"name": "p", "years": [2020, 2050], "data": [1, 0]}],
            },
        )
    with pytest.raises(ft.FigureTemplateError, match="years must increase"):
        ft.draw(
            "emission_pathways",
            {"history": {"name": "h", "years": [2024, 1990], "data": [1, 2]}},
        )
    with pytest.raises(ft.FigureTemplateError, match="has 1 values for 2 years"):
        ft.draw(
            "emission_pathways",
            {"history": {"name": "h", "years": [1990, 2024], "data": [1]}},
        )
    with pytest.raises(ft.FigureTemplateError, match="named twice"):
        ft.draw(
            "emission_pathways",
            {
                "history": history,
                "projections": [
                    {"name": "p", "years": [2030], "data": [1]},
                    {"name": "p", "years": [2040], "data": [1]},
                ],
            },
        )


def test_duration_curves_sort_and_resample_every_series_to_one_grid() -> None:
    year = [float(i % 97) for i in range(8760)]
    figure = ft.draw(
        "duration_curves",
        {
            "series": [
                {"name": "DE", "data": year},
                {"name": "FR", "data": [3, None, 9, 1]},
            ]
        },
    )

    _valid(figure)
    option = figure["option"]
    rows = figure["datasets"]["curves"]["rows"]
    assert figure["datasets"]["curves"]["columns"] == ["share", "DE", "FR"]
    # 400 grid rows plus FR's own 50 % point, which falls between two.
    assert len(rows) == 401
    assert rows[0] == [0.0, 96.0, 9.0]
    assert rows[-1] == [100.0, 0.0, 1.0]
    assert rows[1][2] is None
    assert [r for r in rows if r[2] == 3.0] == [[50.0, None, 3.0]]
    de = [r[1] for r in rows if r[1] is not None]
    assert len(de) == 400
    assert de == sorted(de, reverse=True)
    assert option["xAxis"]["name"] == "Share of hours (%)"
    assert option["xAxis"]["max"] == 100
    assert option["yAxis"]["name"] == "EUR/MWh"
    assert option["legend"]["data"] == ["DE", "FR"]
    assert option["tooltip"]["axisPointer"]["type"] == "cross"
    first, second = option["series"]
    assert first["lineStyle"] == {"color": ft.SCENARIO_PALETTE[0], "width": 2}
    assert first["itemStyle"] == {"color": ft.SCENARIO_PALETTE[0]}
    assert first["connectNulls"] is True
    assert first["showSymbol"] is False
    assert second["lineStyle"]["color"] == ft.SCENARIO_PALETTE[1]
    assert "markLine" not in first
    assert figure["height"] == 360


def test_duration_curves_thin_past_the_palette_and_mark_negative_values() -> None:
    figure = ft.draw(
        "duration_curves",
        {"series": [{"name": f"s{i}", "data": [i, -1.0, 2.0]} for i in range(9)]},
    )

    option = figure["option"]
    assert len(figure["datasets"]["curves"]["rows"]) == 3
    assert option["series"][0]["lineStyle"] == {
        "color": ft.SCENARIO_PALETTE[0],
        "width": 1.2,
        "opacity": 0.85,
    }
    assert option["series"][8]["lineStyle"]["color"] == ft.SCENARIO_PALETTE[0]
    assert option["series"][0]["markLine"]["data"] == [{"yAxis": 0}]
    assert option["xAxis"]["axisLine"] == {"onZero": False}
    single = ft.draw("duration_curves", {"series": [{"name": "DE", "data": [1, 2]}]})
    assert "legend" not in single["option"]
    with pytest.raises(ft.FigureTemplateError, match="'DE' needs at least two values"):
        ft.draw("duration_curves", {"series": [{"name": "DE", "data": [1, None]}]})


def test_time_series_draw_a_line_per_series_and_a_band_as_two_silent_lines() -> None:
    figure = ft.draw(
        "time_series",
        {
            "snapshots": ["2013-01-14T00:00", "2013-01-14T01:00", "2013-01-14T02:00"],
            "series": [
                {"name": "DE", "data": [10, 20, 15]},
                {"name": "FR", "data": [8, 9, 7]},
            ],
            "bands": {"DE": {"low": [5, 10, None], "high": [15, 30, 20]}},
        },
    )

    _valid(figure)
    option = figure["option"]
    assert figure["datasets"]["series"] == {
        "columns": ["snapshot", "DE", "FR", "DE low", "DE range"],
        "rows": [
            ["2013-01-14T00:00", 10.0, 8.0, 5.0, 10.0],
            ["2013-01-14T01:00", 20.0, 9.0, 10.0, 20.0],
            ["2013-01-14T02:00", 15.0, 7.0, None, None],
        ],
    }
    names = [(s["name"], s.get("stack")) for s in option["series"]]
    assert names == [
        ("DE", None),
        ("\u200bDE low", "band DE"),
        ("\u200bDE range", "band DE"),
        ("FR", None),
    ]
    floor, band = option["series"][1], option["series"][2]
    assert floor["silent"] is True
    assert floor["tooltip"] == {"show": False}
    assert floor["lineStyle"] == {"opacity": 0}
    assert "areaStyle" not in floor
    assert band["areaStyle"] == {"color": ft.SCENARIO_PALETTE[0], "opacity": 0.15}
    assert option["legend"]["data"] == ["DE", "FR"]
    assert option["xAxis"]["type"] == "time"
    assert option["xAxis"]["axisLine"] == {"onZero": False}
    assert option["dataZoom"] == [{"type": "inside"}]
    assert option["grid"]["bottom"] == 8
    assert "markLine" not in option["series"][0]
    assert figure["height"] == 360


def test_time_series_add_the_slider_past_a_thousand_snapshots_and_refuse_more() -> None:
    n = 1001
    figure = ft.draw(
        "time_series",
        {
            "snapshots": [f"s{i}" for i in range(n)],
            "series": [{"name": "DE", "data": [-1.0] * n}],
        },
    )

    option = figure["option"]
    assert [z["type"] for z in option["dataZoom"]] == ["inside", "slider"]
    assert option["grid"]["bottom"] == 64
    assert option["series"][0]["markLine"]["data"] == [{"yAxis": 0}]
    assert "legend" not in option
    with pytest.raises(ft.FigureTemplateError, match="4001 snapshots is over"):
        ft.draw(
            "time_series",
            {"snapshots": ["x"] * 4001, "series": [{"name": "DE", "data": [1] * 4001}]},
        )


def test_time_series_refuse_mismatched_series_and_stray_bands() -> None:
    snapshots = ["a", "b"]
    with pytest.raises(
        ft.FigureTemplateError, match="'DE' has 3 values for 2 snapshots"
    ):
        ft.draw(
            "time_series",
            {"snapshots": snapshots, "series": [{"name": "DE", "data": [1, 2, 3]}]},
        )
    with pytest.raises(ft.FigureTemplateError, match="band 'FR' names no series"):
        ft.draw(
            "time_series",
            {
                "snapshots": snapshots,
                "series": [{"name": "DE", "data": [1, 2]}],
                "bands": {"FR": {"low": [0, 0], "high": [1, 1]}},
            },
        )
    with pytest.raises(ft.FigureTemplateError, match="band 'DE' does not match"):
        ft.draw(
            "time_series",
            {
                "snapshots": snapshots,
                "series": [{"name": "DE", "data": [1, 2]}],
                "bands": {"DE": {"low": [0], "high": [1, 1]}},
            },
        )
    with pytest.raises(ft.FigureTemplateError, match="names must be unique"):
        ft.draw(
            "time_series",
            {
                "snapshots": snapshots,
                "series": [
                    {"name": "DE", "data": [1, 2]},
                    {"name": "DE", "data": [1, 2]},
                ],
            },
        )


# --- cost breakdown ------------------------------------------------------------


def _breakdown(scenarios: list[str], **components: list[float]) -> dict:
    return {
        "scenarios": scenarios,
        "components": [{"name": n, "data": d} for n, d in components.items()],
    }


def test_cost_breakdown_keeps_scenario_order_and_stacks_every_component() -> None:
    figure = ft.draw(
        "cost_breakdown",
        _breakdown(["c", "a", "b"], onwind=[1, 5, 3], CCGT=[2, 6, 1]),
    )

    _valid(figure)
    option = figure["option"]
    assert option["xAxis"]["data"] == ["c", "a", "b"]
    assert option["yAxis"]["name"] == "bn EUR/a"
    assert [s["name"] for s in option["series"]] == ["onwind", "CCGT"]
    assert all(s["stack"] == "cost" for s in option["series"])
    assert all("itemStyle" not in s for s in option["series"])
    assert option["series"][0]["data"] == [1, 5, 3]
    assert option["legend"]["data"] == ["onwind", "CCGT"]
    assert option["tooltip"] == {"trigger": "item"}
    assert figure["height"] == 360


def test_cost_breakdown_keeps_a_revenue_and_goes_horizontal_past_twelve() -> None:
    twelve = [f"s{i}" for i in range(12)]
    vertical = ft.draw(
        "cost_breakdown",
        _breakdown(twelve, onwind=[1.0] * 12, exports=[-0.5] * 12),
    )
    assert vertical["option"]["xAxis"]["type"] == "category"
    assert vertical["option"]["series"][1]["data"] == [-0.5] * 12

    thirteen = [*twelve, "s12"]
    horizontal = ft.draw("cost_breakdown", _breakdown(thirteen, onwind=[1.0] * 13))
    _valid(horizontal)
    assert horizontal["option"]["yAxis"]["type"] == "category"
    assert horizontal["option"]["yAxis"]["inverse"] is True
    assert horizontal["option"]["yAxis"]["data"] == thirteen
    assert horizontal["option"]["xAxis"]["name"] == "bn EUR/a"

    long_name = ft.draw(
        "cost_breakdown",
        _breakdown(["base", "a name of nineteen c"], onwind=[1.0, 2.0]),
    )
    assert long_name["option"]["yAxis"]["type"] == "category"


def test_cost_breakdown_refuses_a_wrong_length_and_too_many_components() -> None:
    with pytest.raises(ft.FigureTemplateError, match="has 2 values for 3 scenarios"):
        ft.draw("cost_breakdown", _breakdown(["a", "b", "c"], onwind=[1, 2]))
    many = {f"carrier{i}": [1.0] for i in range(51)}
    with pytest.raises(ft.FigureTemplateError, match="51 components exceed the 50"):
        ft.draw("cost_breakdown", _breakdown(["a"], **many))


# --- cost treemap --------------------------------------------------------------


def _items(*triples: tuple[str, str | None, float]) -> list[dict]:
    return [{"name": n, "sector": s, "value": v} for n, s, v in triples]


def test_cost_treemap_nests_sectors_in_first_appearance_order_with_other_last() -> None:
    figure = ft.draw(
        "cost_treemap",
        {
            "items": _items(
                ("air heat pump", "Heat", 2.0),
                ("onwind", "Power", 5.0),
                ("gas", None, 1.0),
                ("gas boiler", "Heat", 0.5),
            )
        },
    )

    _valid(figure)
    series = figure["option"]["series"][0]
    assert series["type"] == "treemap"
    assert series["name"] == "Total"
    assert series["colorBy"] == "data"
    assert series["nodeClick"] == "zoomToNode"
    assert series["roam"] is False
    assert series["breadcrumb"]["show"] is True
    assert series["upperLabel"]["show"] is True
    assert "leafDepth" not in series
    assert len(series["levels"]) == 3
    assert [d["name"] for d in series["data"]] == ["Heat", "Power", "other"]
    assert all(d["itemStyle"]["color"] == ft._NEUTRAL for d in series["data"])
    assert all(d["itemStyle"]["borderColor"] == ft._NEUTRAL for d in series["data"])
    assert series["levels"][0]["upperLabel"] == {"show": False}
    assert series["levels"][0]["itemStyle"]["borderColor"] == "transparent"
    assert [c["name"] for c in series["data"][0]["children"]] == [
        "air heat pump",
        "gas boiler",
    ]
    assert all("itemStyle" not in c for d in series["data"] for c in d["children"])
    assert figure["option"]["tooltip"]["formatter"] == "{b}: {c} bn EUR/a"


def test_cost_treemap_by_sector_colours_headers_and_leaves_from_the_palette() -> None:
    figure = ft.draw(
        "cost_treemap",
        {
            "items": _items(
                ("onwind", "Power", 5.0),
                ("solar", "Power", 3.0),
                ("air heat pump", "Heat", 2.0),
                ("gas", None, 1.0),
            ),
            "colour_by": "sector",
            "unit": "MEUR/a",
        },
    )

    _valid(figure)
    series = figure["option"]["series"][0]
    colours = [d["itemStyle"]["color"] for d in series["data"]]
    assert colours == [
        ft.SCENARIO_PALETTE[0],
        ft.SCENARIO_PALETTE[1],
        ft._GRAPH_OTHER_COLOR,
    ]
    for sector in series["data"]:
        assert sector["itemStyle"]["borderColor"] == sector["itemStyle"]["color"]
        for child in sector["children"]:
            assert child["itemStyle"]["color"] == sector["itemStyle"]["color"]
    assert series["levels"][2]["itemStyle"]["borderWidth"] == 1
    assert figure["option"]["tooltip"]["formatter"] == "{b}: {c} MEUR/a"


def test_cost_treemap_with_one_sector_is_flat() -> None:
    power = _items(("onwind", "Power", 5.0), ("solar", "Power", 3.0))
    figure = ft.draw(
        "cost_treemap", {"items": power, "colour_by": "sector", "scenario": "base"}
    )

    _valid(figure)
    series = figure["option"]["series"][0]
    assert series["name"] == "base"
    assert series["upperLabel"]["show"] is False
    assert len(series["levels"]) == 2
    assert [d["name"] for d in series["data"]] == ["onwind", "solar"]
    assert all("children" not in d and "itemStyle" not in d for d in series["data"])

    no_sector = ft.draw(
        "cost_treemap", {"items": _items(("onwind", None, 5.0), ("solar", None, 3.0))}
    )
    assert all("children" not in d for d in no_sector["option"]["series"][0]["data"])


def test_cost_treemap_drops_zeros_and_refuses_duplicates() -> None:
    figure = ft.draw(
        "cost_treemap",
        {"items": _items(("onwind", "Power", 5.0), ("coal", "Power", 0.0))},
    )
    assert [d["name"] for d in figure["option"]["series"][0]["data"]] == ["onwind"]
    assert "title" not in figure["option"]

    with pytest.raises(ft.FigureTemplateError, match="nothing to draw"):
        ft.draw("cost_treemap", {"items": _items(("onwind", "Power", 0.0))})
    with pytest.raises(ft.FigureTemplateError, match="'onwind' is listed twice"):
        ft.draw(
            "cost_treemap",
            {"items": _items(("onwind", "Power", 5.0), ("onwind", "Heat", 1.0))},
        )


def test_cost_treemap_puts_revenues_in_a_second_titled_panel_below() -> None:
    figure = ft.draw(
        "cost_treemap",
        {
            "items": _items(
                ("onwind", "Power", 5.0),
                ("air heat pump", "Heat", 2.0),
                ("co2 sequestered", "Carbon", -1.5),
                ("V2G", "Transport", -0.4),
            ),
            "scenario": "base",
            "colour_by": "sector",
        },
    )

    _valid(figure)
    option = figure["option"]
    assert [t["text"] for t in option["title"]] == ["Cost · base", "Revenues · base"]
    assert option["tooltip"]["formatter"] == "{a} · {b}: {c} bn EUR/a"
    cost, revenue = option["series"]
    assert (cost["name"], revenue["name"]) == ("Cost", "Revenues")
    assert [d["name"] for d in cost["data"]] == ["Power", "Heat"]
    assert [d["name"] for d in revenue["data"]] == ["Carbon", "Transport"]
    # Magnitudes: a treemap cell cannot be negative.
    assert [c["value"] for d in revenue["data"] for c in d["children"]] == [1.5, 0.4]
    # Stacked geometry: title, breadcrumb, tree, gap, title, breadcrumb, tree.
    assert option["title"][0]["top"] == 0
    assert cost["breadcrumb"]["top"] == ft._TREEMAP_TITLE
    assert cost["top"] > cost["breadcrumb"]["top"]
    assert (
        option["title"][1]["top"]
        == cost["top"] + cost["height"] + ft._TREEMAP_PANEL_GAP
    )
    assert revenue["top"] + revenue["height"] == figure["height"]
    # One palette over both panels: the four sectors take four colours.
    colours = [d["itemStyle"]["color"] for s in (cost, revenue) for d in s["data"]]
    assert colours == list(ft.SCENARIO_PALETTE[:4])

    only_revenue = ft.draw(
        "cost_treemap", {"items": _items(("co2 sequestered", "Carbon", -1.5))}
    )
    assert [t["text"] for t in only_revenue["option"]["title"]] == ["Revenues"]
    assert only_revenue["option"]["series"][0]["name"] == "Revenues"
    assert only_revenue["option"]["series"][0]["upperLabel"]["show"] is False


# --- dispatch ------------------------------------------------------------------


def test_unknown_kind_and_bad_payload_are_refused_with_the_reason() -> None:
    with pytest.raises(ft.FigureTemplateError, match="unknown figure kind 'pie'"):
        ft.draw("pie", {})
    with pytest.raises(ft.FigureTemplateError, match="categories"):
        ft.draw("grouped_bars", {"series": [], "unit": "GW"})


def test_every_kind_is_dispatched() -> None:
    assert set(ft.KINDS) == set(ft._MODELS) == set(ft._DRAWERS)


def _six_by_use(unit: str = "MW") -> dict[str, object]:
    snapshots = ["2013-01-14T00:00", "2013-01-14T01:00", "2013-01-14T02:00"]
    series = [
        {
            "name": use,
            "variant": variant,
            "data": [base * scale for base in (10, 20, 15)],
        }
        for use, scale in (("Heat", 9000.0), ("Industry", 3000.0), ("Power", 1200.0))
        for variant in ("today", "500")
    ]
    return {"snapshots": snapshots, "series": series, "unit": unit}


def test_time_series_refuse_a_seventh_line_and_append_the_guidance_once() -> None:
    payload = _six_by_use()
    payload["series"] = [*payload["series"], {"name": "Transport", "data": [1, 2, 3]}]  # type: ignore[misc]
    with pytest.raises(ft.FigureTemplateError) as excinfo:
        ft.draw("time_series", payload)

    detail = excinfo.value.detail
    assert detail.startswith("7 lines is over the 6 one chart carries")
    assert "energy_balance" in detail
    assert detail.count("Line chart guidance") == 1
    assert detail.count("Colour guidance") == 1
    assert detail.index("Line chart guidance") < detail.index("Colour guidance")
    assert detail.rstrip().endswith("or none.")
    # A refusal of a kind without guidance carries none.
    with pytest.raises(ft.FigureTemplateError) as bare:
        ft.draw("emission_pathways", {"pathways": []})
    assert "guidance" not in bare.value.detail


def test_time_series_colour_the_quantity_and_dash_the_variant() -> None:
    drawn = ft.draw_with_notes("time_series", _six_by_use())

    _valid(drawn.figure)
    option = drawn.figure["option"]
    lines = option["series"]
    assert [s["name"] for s in lines] == [
        "Heat — today",
        "Heat — 500",
        "Industry — today",
        "Industry — 500",
        "Power — today",
        "Power — 500",
    ]
    assert option["legend"]["data"] == [s["name"] for s in lines]
    heat_today, heat_500, industry_today = lines[0], lines[1], lines[2]
    assert heat_today["lineStyle"] == {"color": ft.SCENARIO_PALETTE[0], "width": 3}
    assert heat_500["lineStyle"] == {
        "color": ft.SCENARIO_PALETTE[0],
        "width": 3,
        "type": "dashed",
    }
    assert industry_today["lineStyle"]["color"] == ft.SCENARIO_PALETTE[1]
    assert drawn.figure["datasets"]["series"]["columns"][1:3] == [
        "Heat — today",
        "Heat — 500",
    ]
    # Four variants are one more than the line styles tell apart.
    four = _six_by_use()
    four["series"] = [  # type: ignore[misc]
        {"name": "Heat", "variant": v, "data": [1, 2, 3]} for v in "abcd"
    ]
    with pytest.raises(ft.FigureTemplateError, match="4 variants is over the 3"):
        ft.draw("time_series", four)
    # The same name twice under one variant is still a duplicate.
    twice = _six_by_use()
    twice["series"] = [  # type: ignore[misc]
        {"name": "Heat", "variant": "a", "data": [1, 2, 3]},
        {"name": "Heat", "variant": "a", "data": [1, 2, 3]},
    ]
    with pytest.raises(ft.FigureTemplateError, match="must be unique"):
        ft.draw("time_series", twice)


def test_time_series_climb_the_power_ladder_and_leave_prices_alone() -> None:
    drawn = ft.draw_with_notes("time_series", _six_by_use())

    assert drawn.figure["option"]["yAxis"]["name"] == "GW"
    rows = drawn.figure["datasets"]["series"]["rows"]
    assert rows[0][1:3] == [90.0, 90.0]  # 90,000 MW -> 90 GW
    assert rows[0][5] == 12.0
    assert "values scaled from MW to GW" in drawn.notes

    energy = ft.draw_with_notes(
        "time_series",
        {
            "snapshots": ["a", "b"],
            "series": [{"name": "DE", "data": [2.5e6, 1.0e6]}],
            "unit": "MWh",
        },
    )
    assert energy.figure["option"]["yAxis"]["name"] == "TWh"
    assert energy.figure["datasets"]["series"]["rows"][0][1] == 2.5

    price = ft.draw_with_notes(
        "time_series",
        {
            "snapshots": ["a", "b"],
            "series": [{"name": "DE", "data": [1500.0, 2200.0]}],
            "unit": "EUR/MWh",
        },
    )
    assert price.figure["option"]["yAxis"]["name"] == "EUR/MWh"
    assert price.figure["datasets"]["series"]["rows"][0][1] == 1500.0
    assert not any("scaled" in note for note in price.notes)

    small = ft.draw_with_notes(
        "time_series",
        {"snapshots": ["a", "b"], "series": [{"name": "DE", "data": [400, 900]}]},
    )
    assert small.figure["option"]["yAxis"]["name"] == "EUR/MWh"


def test_time_series_note_flat_series_and_few_points_and_draw_keeps_the_figure() -> (
    None
):
    payload = {
        "snapshots": [f"2013-{m:02d}-01" for m in range(1, 13)],
        "series": [
            {"name": "gas DRI", "data": [12719.0] * 12},
            {"name": "CCGT", "data": [float(v) for v in range(12)]},
        ],
        "unit": "MW",
    }
    drawn = ft.draw_with_notes("time_series", payload)

    assert drawn.notes == [
        "values scaled from MW to GW",
        "flat over the whole period, a number for the text rather than a line: gas DRI",
        (
            "12 points only; a time series usually reads better at daily or finer "
            "resolution"
        ),
    ]
    assert ft.draw("time_series", payload) == drawn.figure
    # A kind whose builder returns a bare figure comes back with no notes.
    bars = ft.draw_with_notes(
        "grouped_bars",
        {"categories": ["a"], "series": [{"name": "s", "data": [1]}], "unit": "GW"},
    )
    assert bars.notes == []
    assert set(ft.GUIDANCE) == {
        "sankey",
        "time_series",
        "grouped_bars",
        "stacked_bars",
        "cost_breakdown",
        "duration_curves",
        "energy_balance",
    }
    assert ft.GUIDANCE["time_series"].startswith(ft.TIME_SERIES_GUIDANCE)
    assert ft.GUIDANCE["grouped_bars"].startswith(ft.BARS_GUIDANCE)
    assert ft.GUIDANCE["energy_balance"].startswith(ft.ENERGY_BALANCE_GUIDANCE)
    coloured = {k: g for k, g in ft.GUIDANCE.items() if k != "sankey"}
    assert all(g.rstrip().endswith("or none.") for g in coloured.values())
    assert ft.GUIDANCE["sankey"] == ft.SANKEY_GUIDANCE


# --- bars over time, colours chosen for meaning --------------------------------

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun"]
MONTHS += ["Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _period_groups(networks: tuple[str, ...] = ("today", "500")) -> dict[str, Any]:
    categories = [f"{m} · {n}" for n in networks for m in MONTHS]
    return {
        "categories": categories,
        "series": [
            {"name": use, "data": [float(i + k) for i in range(len(categories))]}
            for k, use in enumerate(["Power", "Heat", "Industry", "Other"])
        ],
        "unit": "MW",
    }


def test_categories_that_read_as_periods_are_told_from_things() -> None:
    periods = ["Nov · today", "2013-01-14T00:00", "2030", "12:00", "Q3", "week 12"]
    things = ["H2", "CCGT", "gas for industry", "onwind", "battery storage"]

    assert all(ft._looks_like_period(p) for p in periods)
    assert not any(ft._looks_like_period(t) for t in things)
    assert ft._period_categories([*MONTHS, "other"])
    assert not ft._period_categories(["2030", "onwind", "solar"])


def test_grouped_bars_refuse_periods_as_groups_and_crowds_with_the_guidance() -> None:
    with pytest.raises(ft.FigureTemplateError) as periods:
        ft.draw("grouped_bars", _period_groups())
    detail = periods.value.detail
    assert detail.startswith("24 categories read as periods (Jan · today, Feb · today")
    assert "stacked_bars over the periods in order" in detail
    assert detail.count("Bar chart guidance") == 1
    assert detail.count("Colour guidance") == 1

    crowd = {
        "categories": [f"c{i}" for i in range(13)],
        "series": [
            {"name": "a", "data": [1.0] * 13},
            {"name": "b", "data": [2.0] * 13},
        ],
        "unit": "GW",
    }
    with pytest.raises(ft.FigureTemplateError, match="13 groups of 2 bars"):
        ft.draw("grouped_bars", crowd)

    many = {
        "categories": ["onwind", "solar"],
        "series": [{"name": f"s{i}", "data": [1.0, 2.0]} for i in range(7)],
        "unit": "GW",
    }
    with pytest.raises(ft.FigureTemplateError, match="7 series is over the 6"):
        ft.draw("grouped_bars", many)

    # A handful of planning horizons as groups still reads; so does one
    # series over any number of carriers.
    horizons = {
        "categories": ["2030", "2035", "2040", "2045", "2050"],
        "series": [
            {"name": "onwind", "data": [1.0, 2, 3, 4, 5]},
            {"name": "solar", "data": [2.0, 3, 4, 5, 6]},
        ],
        "unit": "GW",
    }
    _valid(ft.draw("grouped_bars", horizons))
    single = {
        "categories": [f"carrier {i}" for i in range(30)],
        "series": [{"name": "base", "data": [float(i) for i in range(30)]}],
        "unit": "GW",
    }
    _valid(ft.draw("grouped_bars", single))


def test_stacked_bars_over_periods_keep_the_order_and_stay_vertical() -> None:
    payload = {
        "categories": MONTHS,
        "series": [
            {"name": "Power", "data": [12.0 - i for i in range(12)]},
            {"name": "Heat", "data": [float(i) for i in range(12)]},
        ],
        "unit": "GW",
    }
    figure = ft.draw("stacked_bars", payload)

    _valid(figure)
    option = figure["option"]
    assert option["xAxis"]["type"] == "category"
    assert option["xAxis"]["data"] == MONTHS
    assert option["series"][0]["data"][:3] == [12.0, 11.0, 10.0]
    assert "itemStyle" not in option["series"][0]  # the client colours it

    too_many = {
        "categories": [f"2013-{m:02d}-{d:02d}" for m in (1, 2) for d in range(1, 14)],
        "series": [{"name": "Power", "data": [1.0] * 26}],
        "unit": "GW",
    }
    with pytest.raises(ft.FigureTemplateError, match="26 periods is more than bars"):
        ft.draw("stacked_bars", too_many)


def test_chosen_colours_paint_every_kind_that_takes_a_series() -> None:
    heat, industry, power = "#c0392b", "#4b5563", "#1d4ed8"
    lines = _six_by_use()
    for entry in lines["series"]:  # type: ignore[attr-defined]
        entry["colour"] = {"Heat": heat, "Industry": industry, "Power": power}[
            entry["name"]
        ]
    drawn = ft.draw_with_notes("time_series", lines)
    styles = [s["lineStyle"] for s in drawn.figure["option"]["series"]]
    assert [s["color"] for s in styles] == [
        heat,
        heat,
        industry,
        industry,
        power,
        power,
    ]
    assert styles[1]["type"] == "dashed"

    bars = ft.draw(
        "grouped_bars",
        {
            "categories": ["onwind", "solar"],
            "series": [
                {"name": "Heat", "data": [1.0, 2.0], "colour": heat},
                {"name": "Power", "data": [2.0, 3.0], "colour": power},
            ],
            "unit": "GW",
        },
    )
    assert [s["itemStyle"]["color"] for s in bars["option"]["series"]] == [heat, power]

    stacked = ft.draw(
        "stacked_bars",
        {
            "categories": ["DE", "FR"],
            "series": [
                {"name": "Heat", "data": [1.0, 2.0], "colour": heat},
                {"name": "Power", "data": [2.0, 3.0], "colour": power},
            ],
            "unit": "GW",
        },
    )
    assert [s["itemStyle"]["color"] for s in stacked["option"]["series"]] == [
        heat,
        power,
    ]

    cost = ft.draw(
        "cost_breakdown",
        {
            "scenarios": ["base"],
            "components": [
                {"name": "Heat", "data": [1.0], "colour": heat},
                {"name": "Power", "data": [2.0], "colour": power},
            ],
        },
    )
    assert [s["itemStyle"]["color"] for s in cost["option"]["series"]] == [heat, power]

    curves = ft.draw(
        "duration_curves",
        {
            "series": [
                {"name": "Heat", "data": [1.0, 2.0, 3.0], "colour": heat},
                {"name": "Power", "data": [3.0, 1.0, 2.0], "colour": power},
            ]
        },
    )
    assert [s["lineStyle"]["color"] for s in curves["option"]["series"]] == [
        heat,
        power,
    ]

    balance = ft.draw(
        "energy_balance",
        {
            "snapshots": ["a", "b"],
            "supply": {"gas": [1.0, 2.0]},
            "withdrawal": {"Heat": [1.0, 1.0], "Power": [0.0, 1.0]},
            "colours": {"Heat": heat, "Power": power},
        },
    )
    areas = balance["option"]["series"]
    assert "itemStyle" not in areas[0]  # gas: the client's carrier colour
    assert areas[1]["areaStyle"]["color"] == heat
    assert areas[2]["lineStyle"] == {"width": 0.5, "color": power}


def test_colours_are_refused_half_given_too_alike_too_pale_or_by_category() -> None:
    def lines(*colours: str | None) -> dict[str, object]:
        return {
            "snapshots": ["a", "b"],
            "series": [
                {"name": f"s{i}", "data": [1.0, 2.0], "colour": c}
                for i, c in enumerate(colours)
            ],
            "unit": "GW",
        }

    with pytest.raises(ft.FigureTemplateError, match="colour every series or none"):
        ft.draw("time_series", lines("#c0392b", None))
    with pytest.raises(ft.FigureTemplateError, match="too pale"):
        ft.draw("time_series", lines("#f5f5dc", "#1d4ed8"))
    with pytest.raises(ft.FigureTemplateError, match="too dark"):
        ft.draw("time_series", lines("#111827", "#1d4ed8"))
    with pytest.raises(ft.FigureTemplateError, match="too alike"):
        ft.draw("time_series", lines("#1d4ed8", "#1d4fd9"))
    with pytest.raises(ft.FigureTemplateError, match="should match pattern"):
        ft.draw("time_series", lines("blue", "#1d4ed8"))
    same_name = _six_by_use()
    same_name["series"][0]["colour"] = "#c0392b"  # type: ignore[index]
    with pytest.raises(ft.FigureTemplateError, match="carries two colours"):
        ft.draw("time_series", same_name)

    with pytest.raises(ft.FigureTemplateError, match="drop the series colours"):
        ft.draw(
            "grouped_bars",
            {
                "categories": ["onwind"],
                "series": [
                    {"name": "a", "data": [1.0], "colour": "#c0392b"},
                    {"name": "b", "data": [1.0], "colour": "#1d4ed8"},
                ],
                "unit": "GW",
                "colour_by": "category",
            },
        )
    with pytest.raises(ft.FigureTemplateError, match="neither a supply nor"):
        ft.draw(
            "energy_balance",
            {
                "snapshots": ["a", "b"],
                "supply": {"gas": [1.0, 2.0]},
                "colours": {"oil": "#c0392b"},
            },
        )
    with pytest.raises(ft.FigureTemplateError, match="must be a #rrggbb colour"):
        ft.draw(
            "energy_balance",
            {
                "snapshots": ["a", "b"],
                "supply": {"gas": [1.0, 2.0]},
                "colours": {"gas": "orange"},
            },
        )
