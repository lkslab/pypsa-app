"""The figure gallery: every chart the app can draw, served to the Figures tab."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.services.agent import figure_gallery, figure_templates
from pypsa_app.backend.services.figures.spec import (
    FigureSpecError,
    validate_figure,
)
from pypsa_app.backend.settings import API_V1_PREFIX

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"

EXPECTED_ROWS = [
    "fig-assumptions",
    "fig-result",
    "fig-cost-breakdown",
    "fig-cost-treemap",
    "fig-capacity-map",
    "fig-energy-flows",
    "fig-dispatch-weeks",
    "fig-conversion-graph",
    "fig-emission-pathways",
    "fig-duration-curves",
    "fig-time-series",
    "fig-extra",
    "render failures",
]


def test_gallery_has_one_row_per_chart_with_two_to_six_variants() -> None:
    rows = figure_gallery.gallery()

    assert [row["name"] for row in rows] == EXPECTED_ROWS
    for row in rows:
        assert 2 <= len(row["variants"]) <= 6, row["name"]
        for variant in row["variants"]:
            assert variant["label"]
            assert variant["quirk"]


def test_every_variant_the_gallery_marks_validated_passes_the_validator() -> None:
    for row in figure_gallery.gallery():
        for variant in row["variants"]:
            if variant["spec"] is None:
                assert variant["error"]
                continue
            payload = json.dumps(variant["spec"]).encode()
            if variant["validated"]:
                assert validate_figure(payload, max_bytes=1 << 24) is not None
            else:
                with pytest.raises(FigureSpecError):
                    validate_figure(payload, max_bytes=1 << 24)


def test_refused_variants_are_the_cycle_and_the_hourly_year() -> None:
    refused = [
        (row["name"], variant["label"], variant["error"])
        for row in figure_gallery.gallery()
        for variant in row["variants"]
        if variant["spec"] is None
    ]

    assert [(r[0], r[1]) for r in refused] == [
        ("fig-result", "Periods as groups, refused"),
        ("fig-energy-flows", "A cycle"),
        ("fig-dispatch-weeks", "An hourly year"),
        ("fig-time-series", "Seven lines, refused"),
    ]
    assert "24 categories read as periods (Jan · today" in refused[0][2]
    assert "Bar chart guidance" in refused[0][2]
    assert "electricity -> battery -> electricity" in refused[1][2]
    assert "8760 snapshots" in refused[2][2]


def _row(name: str) -> dict:
    return next(row for row in figure_gallery.gallery() if row["name"] == name)


def test_cost_breakdown_variants_keep_scenario_order_and_flip_for_long_names() -> None:
    row = _row("fig-cost-breakdown")
    assert [v["label"] for v in row["variants"]] == [
        "Two scenarios, eight carriers",
        "A CO2-price sweep",
        "Eight scenarios, sector-coupled",
        "Fourteen scenarios with long names",
    ]
    two, sweep, coupled, fourteen = (v["spec"]["option"] for v in row["variants"])

    assert two["xAxis"]["data"] == ["base", "no_nuclear"]
    assert all("itemStyle" not in s for s in two["series"])

    assert sweep["xAxis"]["data"] == ["co2_0", "co2_50", "co2_100", "co2_200"]
    exports = next(s for s in sweep["series"] if s["name"] == "exports")
    assert all(v < 0 for v in exports["data"])
    totals = [sum(s["data"][i] for s in sweep["series"]) for i in range(4)]
    assert totals == sorted(totals, reverse=True)

    assert len(coupled["series"]) == 46
    assert len(coupled["legend"]["data"]) == 46
    assert coupled["xAxis"]["type"] == "category"

    assert fourteen["yAxis"]["type"] == "category"
    assert fourteen["yAxis"]["inverse"] is True
    assert len(fourteen["yAxis"]["data"]) == 14


def test_cost_treemap_variants_nest_by_sector_and_flatten_one_sector() -> None:
    row = _row("fig-cost-treemap")
    assert [v["label"] for v in row["variants"]] == [
        "Sector-coupled, by carrier",
        "Sector-coupled, by sector",
        "One sector",
        "Sixty carriers",
        "Costs and revenues",
    ]
    by_carrier, by_sector, one, sixty = (
        v["spec"]["option"]["series"][0] for v in row["variants"][:4]
    )
    split = row["variants"][4]["spec"]["option"]
    sectors = ["Power", "Heat", "Hydrogen", "Fuels", "Industry", "Transport", "Carbon"]

    assert [d["name"] for d in by_carrier["data"]] == sectors
    assert all(
        d["itemStyle"]["color"] == figure_templates._NEUTRAL for d in by_carrier["data"]
    )
    assert all("itemStyle" not in c for d in by_carrier["data"] for c in d["children"])

    assert [d["name"] for d in by_sector["data"]] == sectors
    for parent in by_sector["data"]:
        assert parent["itemStyle"]["color"] != figure_templates._NEUTRAL
        assert all(
            c["itemStyle"]["color"] == parent["itemStyle"]["color"]
            for c in parent["children"]
        )
    leaf_values = lambda s: [c["value"] for d in s["data"] for c in d["children"]]  # noqa: E731
    assert leaf_values(by_sector) == leaf_values(by_carrier)

    assert one["name"] == "base"
    assert one["upperLabel"]["show"] is False
    assert all("children" not in d for d in one["data"])
    assert len(one["data"]) == 11

    assert sum(len(d["children"]) for d in sixty["data"]) == 60

    assert [t["text"] for t in split["title"]] == ["Cost · base", "Revenues · base"]
    cost, revenue = split["series"]
    assert (cost["name"], revenue["name"]) == ("Cost", "Revenues")
    assert revenue["top"] > cost["top"] + cost["height"]
    assert sorted(c["name"] for d in revenue["data"] for c in d["children"]) == [
        "H2 Store",
        "V2G",
        "co2 sequestered",
    ]
    assert sum(len(d["children"]) for d in cost["data"]) == 43


def test_energy_flows_curtailment_leaves_the_renewables_and_the_subsets_draw() -> None:
    row = next(r for r in figure_gallery.gallery() if r["name"] == "fig-energy-flows")

    assert [v["label"] for v in row["variants"]] == [
        "Nine nodes",
        "Twenty-five nodes with long names",
        "Heat supply only",
        "Aviation fuel only",
        "A cycle",
        "One carrier's part",
    ]
    large = row["variants"][1]["spec"]["option"]["series"][0]["links"]
    sources = {link["source"] for link in large if link["target"] == "curtailment"}
    assert sources
    assert all(s.startswith(("onwind", "offwind", "solar")) for s in sources)
    assert row["variants"][2]["spec"] is not None
    assert row["variants"][3]["spec"] is not None


def _gallery_row(name: str) -> dict:
    return next(r for r in figure_gallery.gallery() if r["name"] == name)


def test_emission_pathways_split_data_from_projections_named_at_their_ends() -> None:
    row = _gallery_row("fig-emission-pathways")

    assert [v["label"] for v in row["variants"]] == [
        "Germany: a steady decline",
        "Poland: a transition drop then a plateau",
        "Türkiye: still rising",
    ]
    for variant in row["variants"]:
        option = variant["spec"]["option"]
        history, *projections = option["series"]
        assert history["name"] == "History"
        areas = history["markArea"]["data"]
        assert [a[0]["name"] for a in areas] == ["Historical data", "Projections"]
        assert areas[0][1]["xAxis"] == areas[1][0]["xAxis"] == "2024"
        assert history["markPoint"]["data"][0]["coord"][0] == "2024"
        assert len(projections) == 3
        assert all(p["endLabel"]["formatter"] == "{a}" for p in projections)
        assert all(p["lineStyle"]["type"] == "dashed" for p in projections)
        years = [r[0] for r in variant["spec"]["datasets"]["pathways"]["rows"]]
        assert (years[0], years[-1], len(years)) == ("1990", "2050", 61)
        assert "legend" not in option
    assert row["variants"][0]["spec"]["option"]["title"]["text"] == "Germany"


def test_duration_curves_share_one_grid_and_mark_zero_when_negative() -> None:
    row = _gallery_row("fig-duration-curves")

    assert [v["label"] for v in row["variants"]] == [
        "One bus",
        "Four scenarios, one bus",
        "Thirty country buses",
        "Negative prices",
    ]
    one, four, thirty, negative = (v["spec"] for v in row["variants"])
    assert "legend" not in one["option"]
    assert len(four["option"]["series"]) == 4
    assert len(thirty["option"]["series"]) == 30
    assert len(thirty["datasets"]["curves"]["rows"]) == 400
    assert len(thirty["datasets"]["curves"]["columns"]) == 31
    assert thirty["option"]["series"][0]["lineStyle"]["width"] == 1.2
    assert "markLine" not in four["option"]["series"][0]
    assert negative["option"]["series"][0]["markLine"]["data"] == [{"yAxis": 0}]
    assert negative["option"]["xAxis"]["axisLine"] == {"onZero": False}


def test_time_series_cover_a_week_and_a_resampled_year_with_a_band() -> None:
    row = _gallery_row("fig-time-series")

    assert [v["label"] for v in row["variants"]] == [
        "Three uses in two networks, by line style",
        "Seven lines, refused",
        "One bus, one hourly week",
        "Three scenarios, one week",
        "A year of daily means with the daily range",
        "A scarcity spike and negative hours",
    ]
    by_use, crowd = row["variants"][0], row["variants"][1]
    lines = by_use["spec"]["option"]["series"]
    assert [s["name"] for s in lines] == [
        "Heat — today",
        "Heat — 500",
        "Industry — today",
        "Industry — 500",
        "Power — today",
        "Power — 500",
    ]
    assert lines[0]["lineStyle"]["color"] == lines[1]["lineStyle"]["color"]
    assert [s["lineStyle"]["color"] for s in lines[::2]] == [
        "#c0392b",
        "#4b5563",
        "#1d4ed8",
    ]
    assert lines[1]["lineStyle"]["type"] == "dashed"
    assert "type" not in lines[0]["lineStyle"]
    assert "icon" not in by_use["spec"]["option"]["legend"]  # the dash shows
    assert by_use["spec"]["option"]["yAxis"]["name"] == "GW"
    assert "markLine" not in lines[0]
    assert crowd["spec"] is None
    assert "7 lines is over the 6" in crowd["error"]
    assert "Line chart guidance" in crowd["error"]
    week = row["variants"][2]["spec"]
    assert len(week["datasets"]["series"]["rows"]) == 168
    assert week["datasets"]["series"]["rows"][0][0] == "2013-01-14T00:00"
    assert [z["type"] for z in week["option"]["dataZoom"]] == ["inside"]
    year = row["variants"][4]["spec"]
    assert len(year["datasets"]["series"]["rows"]) == 365
    assert [s["name"] for s in year["option"]["series"]] == [
        "DE",
        "\u200bDE low",
        "\u200bDE range",
    ]
    assert "legend" not in year["option"]  # one series; the band stays unlisted
    spike = row["variants"][5]["spec"]
    assert spike["option"]["series"][0]["markLine"]["data"] == [{"yAxis": 0}]
    assert max(r[1] for r in spike["datasets"]["series"]["rows"]) > 300


def test_only_the_failure_row_carries_an_unvalidated_variant() -> None:
    unvalidated = [
        (row["name"], variant["label"])
        for row in figure_gallery.gallery()
        for variant in row["variants"]
        if not variant["validated"]
    ]

    assert unvalidated == [("render failures", "Unresolved dataset id")]


def test_assumptions_variants_come_from_the_real_builder() -> None:
    row = next(r for r in figure_gallery.gallery() if r["name"] == "fig-assumptions")
    three = row["variants"][1]["spec"]

    # Four panels (both investment units, efficiency, fuel) over the
    # technologies that have each quantity, a horizon legend, the capacity
    # factors of the renewables as ranges.
    assert [t["text"] for t in three["option"]["title"]] == [
        "Investment",
        "Storage energy",
        "Fuel cost",
        "Efficiency",
    ]
    assert set(three["datasets"]) == {
        "h2030",
        "h2040",
        "h2050",
        "capacity_factors",
        "efficiencies",
        "fuels",
    }
    assert [e["name"] for e in three["option"]["legend"]["data"]] == [
        "2030",
        "2040",
        "2050",
    ]
    rows = {r[0]: r for r in three["datasets"]["h2050"]["rows"]}
    assert "hydrogen storage underground" in rows
    assert rows["onwind"][1] == round(1383.3059 * 0.74)
    ranges = [s["name"] for s in three["option"]["series"] if s["type"] == "line"]
    assert ranges == ["solar", "onwind", "offwind", "solar-hsat"]
    assert three["height"] > 360

    sparse = row["variants"][2]["spec"]
    # No technology of the sparse table has a fuel cost or an efficiency
    # row; the efficiency panel stays for the renewables' capacity factors.
    assert [t["text"] for t in sparse["option"]["title"]] == [
        "Investment",
        "Storage energy",
        "Efficiency",
    ]

    heating = row["variants"][3]["spec"]
    # Power and heat share the investment panel: a hidden slot axis carries
    # the dashed line between them and both sector names.
    marks = [s for s in heating["option"]["series"] if s["name"] == "sectors"]
    assert marks
    assert marks[0]["markLine"]["data"] == [{"xAxis": 6}]
    assert [a[0]["name"] for a in marks[0]["markArea"]["data"]] == ["Power", "Heat"]
    slot_axis = heating["option"]["xAxis"][marks[0]["xAxisIndex"]]
    assert slot_axis["type"] == "value"
    assert (slot_axis["min"], slot_axis["max"], slot_axis["show"]) == (0, 10, False)
    cops = [
        s
        for s in heating["option"]["series"]
        if s["type"] == "scatter" and s["data"] and s["data"][0]["name"] == "cop"
    ]
    assert len(cops) == 3
    # The COP is named on its tick, not beside the point.
    assert cops[0]["label"]["formatter"] == "{@[1]}"
    cop_tech = cops[0]["data"][0]["value"][0]
    ticks = [
        e
        for x in heating["option"]["xAxis"]
        if x["type"] == "category"
        for e in x["data"]
        if isinstance(e, dict) and e["value"] == cop_tech
    ]
    assert ticks == [{"value": cop_tech, "unit": "COP"}]

    fuels = row["variants"][4]["spec"]
    hollow = [s for s in fuels["option"]["series"] if s.get("symbol") == "emptyCircle"]
    assert [(s["name"], s["data"][0]["name"]) for s in hollow] == [
        ("BtL", "electricity"),
        ("methanolisation", "heat"),
    ]


def test_map_variants_carry_the_outline_and_the_refusal_free_fallback() -> None:
    row = next(r for r in figure_gallery.gallery() if r["name"] == "fig-capacity-map")
    pies = row["variants"][0]["spec"]
    assert "study" in pies["maps"]
    assert pies["option"]["geo"]["map"] == "study"
    fallback = row["variants"][3]["spec"]
    assert "maps" not in fallback
    assert fallback["option"]["series"][0]["stack"] == "total"


def test_gallery_is_deterministic_across_calls() -> None:
    figure_gallery.gallery.cache_clear()
    first = json.dumps(figure_gallery.gallery(), sort_keys=True)
    figure_gallery.gallery.cache_clear()
    second = json.dumps(figure_gallery.gallery(), sort_keys=True)

    assert first == second


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((agent_router, AGENT_PREFIX))


def test_route_serves_the_rows(app: FastAPI) -> None:
    r = TestClient(app).get(f"{AGENT_PREFIX}/figures/gallery")

    assert r.status_code == 200
    body = r.json()
    assert [row["name"] for row in body] == EXPECTED_ROWS
    variant = body[0]["variants"][0]
    assert set(variant) == {"label", "quirk", "validated", "spec", "error"}
    assert variant["spec"]["version"] == 1
    assert variant["error"] is None
