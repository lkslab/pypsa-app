"""The figure gallery: every chart the app can draw, served to the Figures tab."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.services.agent import figure_gallery
from pypsa_app.backend.services.agent.figure_spec import (
    FigureSpecError,
    validate_figure,
)
from pypsa_app.backend.settings import API_V1_PREFIX

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"

EXPECTED_ROWS = [
    "fig-assumptions",
    "fig-result",
    "fig-capacity-map",
    "fig-energy-flows",
    "fig-dispatch-weeks",
    "fig-conversion-graph",
    "fig-extra",
    "render failures",
]


def test_gallery_has_one_row_per_chart_with_two_to_five_variants() -> None:
    rows = figure_gallery.gallery()

    assert [row["name"] for row in rows] == EXPECTED_ROWS
    for row in rows:
        assert 2 <= len(row["variants"]) <= 5, row["name"]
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
        ("fig-energy-flows", "A cycle"),
        ("fig-dispatch-weeks", "An hourly year"),
    ]
    assert "electricity -> battery -> electricity" in refused[0][2]
    assert "8760 snapshots" in refused[1][2]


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
        "Storage",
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
        "Storage",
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
    assert cops[0]["label"]["formatter"] == "{@[1]}\n{t|COP}"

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
