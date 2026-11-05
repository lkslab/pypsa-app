"""The four store tables of #496's second round: the district heating areas
and the rock temperature at depth (`resource_map` layers through
`inputs/heat.py`), the greenhouse gas history (`inputs/emission_history.py`)
and the final energy use (`inputs/energy_balance.py`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from pypsa_app.backend.schemas.charts import (
    EmissionHistoryQuery,
    EnergyBalanceQuery,
    IndustryHeatQuery,
    ResourceMapQuery,
)
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.inputs import (
    emission_history,
    energy_balance,
    industry_heat,
)
from pypsa_app.backend.services.charts.inputs.catalogue import (
    INPUT_SOURCES,
    input_definition,
    input_plot,
)
from pypsa_app.backend.services.charts.inputs.resource_map import _TEMP_EDGES
from pypsa_app.backend.services.charts.inputs.resource_map import SOURCE as MAPS
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.charts.titles import default_title
from tests.helpers.rundata import FIXTURE
from tests.helpers.settings import settings_override
from tests.helpers.storedata import (
    BALANCE_ROWS,
    DH_AREAS,
    INDUSTRY_HEAT_ROWS,
    write_demo_store,
)

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def demo_store(tmp_path: Path, _restore_installed_settings: None) -> None:
    settings_override(data_dir=str(tmp_path))
    write_demo_store()


def _map(**query: Any) -> dict[str, Any]:
    return MAPS.render(
        "map", ResourceMapQuery(**query), FIXTURE, tiles=None
    ).model_dump()


def _overlay(spec: dict[str, Any], kind: str) -> dict[str, Any]:
    series = spec["option"]["series"]
    return next(
        s for s in series if s.get("type") == kind or s.get("customKind") == kind
    )


def _visual(spec: dict[str, Any]) -> dict[str, Any]:
    maps = spec["option"]["visualMap"]
    maps = maps if isinstance(maps, list) else [maps]
    return next(v for v in maps if v["type"] == "piecewise")


def _emissions(**query: Any) -> dict[str, Any]:
    return emission_history.SOURCE.render(
        "area", EmissionHistoryQuery(**query), FIXTURE
    ).model_dump()


def _balance(**query: Any) -> dict[str, Any]:
    return energy_balance.SOURCE.render(
        "bar", EnergyBalanceQuery(**query), FIXTURE
    ).model_dump()


# --- district heating areas -------------------------------------------------


def test_dh_areas_fill_by_heat_demand_per_km2() -> None:
    spec = _map(layer="dh_areas", window={"countries": ["DE"]})
    rows = {row[0]: row for row in spec["data"]["rows"]}
    assert set(rows) == {a[0] for a in DH_AREAS if a[1] == "DE"}
    # Hamburg's area is the denser one
    assert rows[1][4] > rows[2][4]
    assert spec["data"]["columns"][-1] == "gwh_per_km2"
    assert _overlay(spec, "map")["data"]
    assert _visual(spec)["colorKey"]["value"] == "ramp:heatDensity"
    assert "GWh a year of heat demand" in json.dumps(spec)
    notes = " ".join(spec["notes"])
    assert "4.3 TWh of heat demand" in notes
    assert "DE 14%" in notes
    assert "dh_areas.buffer" in notes


def test_dh_areas_name_the_countries_the_model_fills() -> None:
    spec = _map(layer="dh_areas", window={"countries": ["DE", "AT"]})
    notes = " ".join(spec["notes"])
    assert "no areas for AT" in notes
    assert "whole onshore regions" in notes


def test_a_dh_window_without_areas_is_an_error() -> None:
    with pytest.raises(ChartRenderError, match="no district heating area"):
        _map(layer="dh_areas", window={"countries": ["AT"]})


# --- rock temperature ---------------------------------------------------------


def test_temperature_cells_rise_with_depth_and_westward() -> None:
    by_depth = {}
    for depth in (2, 3, 5):
        spec = _map(
            layer="geothermal_temperature",
            depth_km=depth,
            window={"countries": ["DE"]},
        )
        rows = spec["data"]["rows"]
        assert all(r[2] == depth for r in rows)
        by_depth[depth] = sum(r[3] for r in rows) / len(rows)
        west = [r[3] for r in rows if r[0] < 8]
        east = [r[3] for r in rows if r[0] > 13]
        assert min(west) > max(east) - 1
    assert by_depth[2] < by_depth[3] < by_depth[5]


def test_temperature_bands_start_at_the_models_floor() -> None:
    spec = _map(layer="geothermal_temperature", window={"countries": ["DE"]})
    visual = _visual(spec)
    assert visual["colorKey"]["value"] == "ramp:temperature"
    labels = [p["label"] for p in visual["pieces"]]
    assert labels[0] == "under 70 °C"
    assert labels[-1] == "230 °C and over"
    notes = " ".join(spec["notes"])
    assert "reach 70 °C" in notes
    assert "down to 3 km" in notes
    assert "from 1 to 4 km" in notes
    # cells sit on Germany's land only
    assert all(5.8 < r[0] < 15.1 and 47.2 < r[1] < 55.1 for r in spec["data"]["rows"])


def test_the_egs_depth_reads_its_note_against_the_egs_floor() -> None:
    """The 5 km view is the enhanced-geothermal one (the industry topic pins
    it before a geothermal sensitivity): its note reads against the 150 °C
    wellhead floor, not the 70 °C hydrothermal one."""
    spec = _map(
        layer="geothermal_temperature", depth_km=5, window={"countries": ["DE"]}
    )
    notes = " ".join(spec["notes"])
    assert "reach 150 °C" in notes
    assert "enhanced_geothermal.min_temperature" in notes
    assert "geothermal_geology.min_temperature" not in notes
    assert "industrial process heat" in notes
    shallow = _map(
        layer="geothermal_temperature", depth_km=2, window={"countries": ["DE"]}
    )
    assert "reach 70 °C" in " ".join(shallow["notes"])


def _band_edges(spec: dict[str, Any]) -> list[float]:
    """The legend's band edges: the lower bound of every piece after the
    open "under" one."""
    return [p["gte"] for p in _visual(spec)["pieces"][1:]]


def test_every_depth_shares_one_temperature_legend() -> None:
    """A deeper map reads hotter than a shallower one: the depths' bands are
    one fixed scale, both floors among its edges, not each depth's own scale
    from its own floor, where 5 km looked no hotter than 3 km."""
    edges = {
        depth: _band_edges(
            _map(
                layer="geothermal_temperature",
                depth_km=depth,
                window={"countries": ["DE"]},
            )
        )
        for depth in (3, 5)
    }
    assert edges[3] == edges[5] == list(_TEMP_EDGES)
    assert 70.0 in edges[5]
    assert 150.0 in edges[5]


def test_a_wide_window_draws_coarser_cells() -> None:
    narrow = _map(layer="geothermal_temperature", window={"bbox": [8, 49, 12, 52]})
    wide = _map(layer="geothermal_temperature", window={"bbox": [-5, 45, 20, 56]})
    size = {
        name: _overlay(spec, "cells")["cellSize"]
        for name, spec in (("narrow", narrow), ("wide", wide))
    }
    assert size == {"narrow": 0.1, "wide": 0.3}


def test_an_unstored_depth_is_refused_by_the_query() -> None:
    with pytest.raises(ValueError, match="depth_km"):
        ResourceMapQuery(layer="geothermal_temperature", depth_km=4)


# --- emission history ---------------------------------------------------------


def test_emissions_stack_by_sector_with_lulucf_below_zero() -> None:
    spec = _emissions(window={"countries": ["FR"]})
    series = spec["option"]["series"]
    names = {s["name"] for s in series}
    assert {"Energy industries", "Transport", "Agriculture", "LULUCF"} <= names
    assert "International aviation" not in names
    lulucf = [s for s in series if s["name"] == "LULUCF"]
    assert all(v <= 0 for s in lulucf for v in s["data"] if v is not None)
    categories = (
        spec["option"]["xAxis"]["data"]
        if isinstance(spec["option"]["xAxis"], dict)
        else spec["option"]["xAxis"][0]["data"]
    )
    assert categories[0] == "1990"
    assert categories[-1] == "2024"
    assert set(spec["carriers"]) == names
    notes = " ".join(spec["notes"])
    assert "international aviation and shipping" in notes
    assert "the model's emission cap counts CO2 against 1990" in notes


def test_emissions_sum_the_countries_and_drop_one_that_ends_early() -> None:
    both = _emissions(window={"countries": ["DE", "FR", "GB"]})
    notes = " ".join(both["notes"])
    assert "GB left out of the sum" in notes
    years = {row[0] for row in both["data"]["rows"]}
    assert max(years) == 2024
    alone = _emissions(window={"countries": ["GB"]})
    assert max(row[0] for row in alone["data"]["rows"]) == 2018


def test_emissions_note_countries_outside_the_inventory() -> None:
    spec = _emissions(window={"countries": ["DE", "RS"]})
    assert any("no inventory for RS" in n for n in spec["notes"])
    with pytest.raises(ChartRenderError, match="no figure for RS"):
        _emissions(window={"countries": ["RS"]})


def test_the_co2_scope_reads_less_than_all_gases() -> None:
    ghg = _emissions(window={"countries": ["DE"]})
    co2 = _emissions(window={"countries": ["DE"]}, gas="co2")
    total = lambda spec: sum(  # noqa: E731
        r[2] for r in spec["data"]["rows"] if r[0] == 2000 and r[1] != "LULUCF"
    )
    assert total(co2) < total(ghg)
    assert co2["unit"] == "Mt CO2"


# --- energy balance -----------------------------------------------------------


def test_balance_stacks_each_sector_by_carrier_in_the_latest_year() -> None:
    spec = _balance(window={"countries": ["DE"]})
    series = spec["option"]["series"]
    assert {s["name"] for s in series} == {
        "Electricity",
        "Natural gas",
        "Heat",
        "Oil",
    }
    expected = sum(r[4] for r in BALANCE_ROWS if r[0] == "DE")
    drawn = sum(v for s in series for v in s["data"] if isinstance(v, (int, float)))
    assert drawn == pytest.approx(expected)
    assert spec["notes"][0] == f"DE, 2024: {expected:,.0f} TWh final energy use"
    assert spec["encoding"] == {
        "x": "sector",
        "series": "energy_carrier",
        "time": False,
    }


def test_balance_by_country_and_by_year() -> None:
    spec = _balance(window={"countries": ["DE", "FR"]}, by="country", year=2023)
    assert spec["encoding"]["x"] == "country"
    assert "2023" in spec["notes"][0]
    assert any("run to 2024" in n for n in spec["notes"])
    with pytest.raises(ChartRenderError, match="not 1999"):
        _balance(window={"countries": ["DE"]}, year=1999)


def test_balance_leaves_out_a_country_whose_reporting_stopped(tmp_path: Path) -> None:
    rows = [
        ("DE", y, "Industry", "Electricity", 500.0) for y in (2018, 2019, 2023, 2024)
    ] + [("GB", y, "Industry", "Electricity", 400.0) for y in (2018, 2019)]
    # Eurostat's stub after GB stopped reporting
    rows += [("GB", y, "Domestic aviation", "Oil", 3.0) for y in (2023, 2024)]
    path = tmp_path / "energy_balance_summary.csv"
    pd.DataFrame(rows, columns=["country", "year", "sector", "carrier", "twh"]).to_csv(
        path, index=False
    )
    both = energy_balance.balance(path, ("DE", "GB"), None)
    assert both.year == 2024
    assert both.missing == ["GB"]
    assert set(both.table["country"]) == {"DE"}
    assert energy_balance.balance(path, ("GB",), None).year == 2019


def test_balance_names_switzerland_outside_eurostat() -> None:
    spec = _balance(window={"countries": ["DE", "CH"]})
    assert any("CH: the model reads the Swiss BFE" in n for n in spec["notes"])


# --- industrial heat bands ----------------------------------------------------


def _heat(**query: Any) -> dict[str, Any]:
    return industry_heat.SOURCE.render(
        "bar", IndustryHeatQuery(**query), Path()
    ).model_dump()


def test_heat_bands_in_temperature_order_stacked_by_sector() -> None:
    spec = _heat(window={"countries": ["DE"]})
    assert spec["option"]["xAxis"]["data"] == [
        "below 100 °C",
        "100 to 200 °C",
        "200 to 500 °C",
        "above 500 °C",
    ]
    series = {s["name"]: s["data"] for s in spec["option"]["series"]}
    assert list(series) == ["Cement and lime", "Chemicals", "Food and drink"]
    expected = sum(r[3] for r in INDUSTRY_HEAT_ROWS if r[0] == "DE")
    drawn = sum(v for d in series.values() for v in d if isinstance(v, (int, float)))
    assert drawn == pytest.approx(expected)
    assert (
        spec["notes"][0]
        == f"DE: {expected:,.0f} TWh of process heat a year at today's production"
    )
    assert any("81% of it above 100 °C" in n for n in spec["notes"])
    # not the model's `sector` dimension: the client would colour it from the
    # Power/Heat palette, not from the industrial sectors' own colours
    assert spec["encoding"] == {"x": "band", "series": "industry_sector", "time": False}
    assert spec["option"]["series"][0]["colorKey"] == {
        "dimension": "industry_sector",
        "value": "Cement and lime",
    }
    assert spec["carriers"]["Chemicals"]["color"] == "#1f9a7a"


def test_heat_bands_by_country_and_a_country_the_table_lacks() -> None:
    spec = _heat(window={"countries": ["DE", "FR", "CH"]}, by="country")
    assert {s["name"] for s in spec["option"]["series"]} == {"Germany", "France"}
    assert any("no industrial production figure for CH" in n for n in spec["notes"])
    with pytest.raises(ChartRenderError, match="no figure for CH"):
        _heat(window={"countries": ["CH"]})


# --- catalogue, titles, tokens ---------------------------------------------


@pytest.mark.parametrize(
    ("slug", "source", "form", "title"),
    [
        ("i12-district-heating-areas", "resource_map", "map", "District heating areas"),
        (
            "i13-geothermal-temperature",
            "resource_map",
            "map",
            "Rock temperature at 3 km",
        ),
        (
            "i14-emission-history",
            "emission_history",
            "area",
            "Greenhouse gas emissions since 1990",
        ),
        (
            "i15-final-energy-use",
            "energy_balance",
            "bar",
            "Final energy use by sector",
        ),
        (
            "i17-industry-heat-by-temperature-band",
            "industry_heat",
            "bar",
            "Industrial heat demand by temperature band",
        ),
    ],
)
def test_the_new_input_plots_frame_on_countries(
    slug: str, source: str, form: str, title: str
) -> None:
    plot = input_plot(slug)
    assert plot is not None
    definition = input_definition(plot, ["de"], None)
    assert (definition.source, definition.form) == (source, form)
    assert definition.query["window"] == {"countries": ["DE"]}
    assert default_title(definition) == title
    assert source in INPUT_SOURCES


def test_the_heat_ramps_are_in_both_themes() -> None:
    tokens = json.loads(
        (
            REPO / "frontend" / "app" / "src" / "lib" / "registry" / "chart-tokens.json"
        ).read_text()
    )
    for theme in ("light", "dark"):
        for ramp in ("heatDensity", "temperature"):
            assert len(tokens[theme]["ramps"][ramp]) == 5


def test_the_chart_sources_parse_as_definitions() -> None:
    definition = parse_definition(
        "energy_balance", "bar", {"by": "country", "year": 2024}, []
    )
    assert default_title(definition) == "Final energy use by country"
    heat = parse_definition("industry_heat", "bar", {"by": "country"}, [])
    assert (
        default_title(heat) == "Industrial heat demand by temperature band, by country"
    )
    co2 = parse_definition("emission_history", "area", {"gas": "co2"}, [])
    assert default_title(co2) == "CO2 emissions since 1990"
