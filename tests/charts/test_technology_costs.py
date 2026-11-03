"""The technology cost chart: a family of a network's technologies compared
on technology-data, one panel per measure."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.schemas.charts import ChartDefinition
from pypsa_app.backend.services.charts.definition import FORMS
from pypsa_app.backend.services.charts.registry import SOURCES
from pypsa_app.backend.services.charts.sources import technology_costs
from pypsa_app.backend.services.charts.sources.technology_costs import TIMES
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.charts.technology_table import technology_table
from pypsa_app.backend.services.charts.titles import default_title
from tests.charts.helpers import render_spec
from tests.helpers.networks import geothermal_industry_network, technology_network
from tests.helpers.settings import settings_override
from tests.helpers.storedata import write_demo_store

if TYPE_CHECKING:
    from pathlib import Path

BOILER = "decentral gas boiler"
PUMP = "decentral air-sourced heat pump"
HEATER = "decentral resistive heater"
SOLAR = "decentral solar thermal"


@pytest.fixture(autouse=True)
def demo_store(tmp_path: Path, _restore_installed_settings: None) -> None:
    settings_override(data_dir=str(tmp_path))
    write_demo_store()


@pytest.fixture(scope="module")
def network(tmp_path_factory: pytest.TempPathFactory) -> Path:
    record = tmp_path_factory.mktemp("costs") / "toy"
    write_network_record(technology_network(), record)
    return record


def _render(record: Path, **query: Any) -> dict[str, Any]:
    return render_spec("technology_costs", query, [record], ["toy"]).model_dump()


def _rows(spec: dict[str, Any]) -> dict[tuple[str, str], float | None]:
    return {(r[0], r[1]): r[2] for r in spec["data"]["rows"]}


def _order(spec: dict[str, Any]) -> list[str]:
    seen: list[str] = []
    for row in spec["data"]["rows"]:
        if row[0] not in seen:
            seen.append(row[0])
    return seen


def test_registered_as_a_one_network_bar() -> None:
    assert FORMS["technology_costs"]["bar"].max_networks == 1
    assert "technology_costs" in SOURCES


def test_the_family_with_the_largest_capital_cost_is_drawn(network: Path) -> None:
    spec = _render(network)
    # reference first, then the network's rows by capital cost, cut at n
    assert _order(spec) == [BOILER, PUMP, HEATER, SOLAR]
    assert _order(_render(network, n=3)) == [BOILER, PUMP, HEATER]
    assert spec["notes"][0] == (
        f"To build, against {BOILER}: {PUMP} 2.9{TIMES}, "
        f"{HEATER} 0.34{TIMES}. Only {BOILER} emits on site."
    )
    titles = [t["text"] for t in spec["option"]["title"]]
    assert titles == [
        "Investment (EUR/kW)",
        "Fixed O&M (EUR/kW/a)",
        "Running cost (EUR/MWh)",
        "Efficiency (MWh/MWh)",
        "CO2 on site (t/MWh)",
    ]


def test_measures_follow_the_cost_table(network: Path) -> None:
    rows = _rows(_render(network, family="building_heat"))
    assert rows[BOILER, "Investment"] == pytest.approx(396.4958)
    assert rows[BOILER, "Fixed O&M"] == pytest.approx(396.4958 * 0.066924)
    # gas at 28.42 EUR/MWh over 98%, and its 0.198 t/MWh over the same
    assert rows[BOILER, "Running cost"] == pytest.approx(28.4158 / 0.98)
    assert rows[BOILER, "CO2 on site"] == pytest.approx(0.198 / 0.98)
    # electricity has no price in the table: the heat pump's running cost is
    # the run's to set
    assert rows[PUMP, "Running cost"] is None
    assert rows[PUMP, "Efficiency"] == pytest.approx(3.6)
    assert rows[PUMP, "CO2 on site"] == 0.0
    # per 1000 m2 of collector is no capacity: not drawn
    assert rows[SOLAR, "Investment"] is None
    assert rows[SOLAR, "Running cost"] == 0.0


def test_notes_name_each_conversion_and_gap(network: Path) -> None:
    notes = " ".join(_render(network, family="building_heat")["notes"])
    assert f"{HEATER}: the source gives EUR/kWhth, read as EUR/kW_th" in notes
    assert f"{SOLAR} is priced in EUR/1000m2, not per kW" in notes
    assert "electricity has no price in the cost table: the run sets it" in notes
    assert f"{HEATER}, {SOLAR}: from older PyPSA cost assumptions" in notes
    assert "the network names no planning horizon" in notes


def test_an_input_priced_unit_is_drawn_per_unit_out(network: Path) -> None:
    spec = _render(network, family="hydrogen_supply")
    rows = _rows(spec)
    assert _order(spec) == ["SMR", "electrolysis"]
    assert rows["SMR", "Investment"] == pytest.approx(659.1792942 / 0.76)
    assert rows["electrolysis", "Investment"] == pytest.approx(1886.0019 / 0.6217)
    notes = " ".join(spec["notes"])
    assert "SMR: priced per kW of gas in, drawn per kW of hydrogen out" in notes


def test_a_measure_no_row_has_is_dropped(network: Path) -> None:
    spec = _render(network, family="wind_solar")
    titles = [t["text"] for t in spec["option"]["title"]]
    assert titles == [
        "Investment (EUR/kW)",
        "Fixed O&M (EUR/kW/a)",
        "Running cost (EUR/MWh)",
    ]
    assert _order(spec) == ["onwind", "solar-utility"]
    assert spec["notes"][0].endswith("None burns a fuel on site.")


def test_added_rows_keep_to_the_family(network: Path) -> None:
    with pytest.raises(ChartRenderError, match="compared in hydrogen_supply"):
        _render(network, family="building_heat", technologies=["SMR"])
    with pytest.raises(ChartRenderError, match="no technology-data row"):
        _render(network, family="building_heat", technologies=["warp drive"])
    with pytest.raises(ChartRenderError, match="no technology family"):
        _render(network, family="fusion")


def test_the_year_picks_the_table(network: Path) -> None:
    default = _rows(_render(network, family="building_heat"))
    later = _rows(_render(network, family="building_heat", year=2048))
    assert later[PUMP, "Investment"] == pytest.approx(default[PUMP, "Investment"] / 2)
    notes = " ".join(_render(network, family="building_heat", year=2048)["notes"])
    assert "costs_2050.csv" in notes
    assert "names no planning horizon" not in notes


def test_a_network_without_two_of_a_family_is_refused(tmp_path: Path) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2013-01-01", periods=1, freq="h"))
    n.add("Carrier", ["AC", "onwind"])
    n.add("Bus", "b", carrier="AC")
    n.add("Generator", "g", bus="b", carrier="onwind", p_nom=1)
    record = tmp_path / "lonely"
    write_network_record(n, record)
    with pytest.raises(ChartRenderError, match="no two technologies of one family"):
        _render(record)


def test_a_table_for_another_version_is_refused(
    network: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = replace(technology_table(), version="v0.13.0")
    monkeypatch.setattr(technology_costs, "technology_table", lambda: other)
    with pytest.raises(
        ChartRenderError, match=r"reviewed for technology-data v0\.13\.0"
    ):
        _render(network)


def test_the_title_names_the_family() -> None:
    plain = ChartDefinition(
        source="technology_costs", form="bar", query={}, networks=["n"]
    )
    assert default_title(plain) == "Technology costs"
    heat = plain.model_copy(update={"query": {"family": "building_heat"}})
    assert default_title(heat) == "Technology costs: Heat in a building"


def test_an_industry_network_compares_its_process_steam(tmp_path: Path) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2013-01-01", periods=1, freq="h"))
    band = "heat100-200 industry"
    steam = [f"{band} {s}" for s in ("gas", "solid biomass", "electric boiler steam")]
    n.add("Carrier", ["AC", "gas", band, *steam, f"{band} gas CC"])
    n.add("Bus", "elec bus", carrier="AC")
    n.add("Bus", "gas bus", carrier="gas")
    n.add("Bus", "steam bus", carrier=band)
    for carrier in steam:
        n.add(
            "Link",
            f"{carrier} link",
            bus0="gas bus",
            bus1="steam bus",
            carrier=carrier,
            p_nom=1,
        )
    record = tmp_path / "industry"
    write_network_record(n, record)
    spec = _render(record, family="industry_steam")
    rows = _rows(spec)
    order = _order(spec)
    assert order[0] == "gas boiler steam"
    assert set(order) == {
        "gas boiler steam",
        "solid biomass boiler steam",
        "electric boiler steam",
    }
    assert rows["gas boiler steam", "Investment"] == pytest.approx(57.5516)
    assert rows["electric boiler steam", "Efficiency"] == pytest.approx(0.99)
    # electricity is the run's to price: only its O&M is drawn
    assert rows["electric boiler steam", "Running cost"] == pytest.approx(1.1079)
    assert rows["gas boiler steam", "CO2 on site"] == pytest.approx(0.198 / 0.93)
    notes = " ".join(spec["notes"])
    assert "a capture plant the run adds" in notes


def test_geothermal_industry_heat_is_skipped_not_mismatched(tmp_path: Path) -> None:
    # the fork's geothermal link into the band is priced off the region's
    # supply curve: no technology-data row, so the band's steam comparison
    # draws the boiler and the heat pump beside it and leaves it out
    record = tmp_path / "geothermal"
    write_network_record(geothermal_industry_network(), record)
    spec = _render(record, family="industry_steam")
    assert _order(spec) == ["gas boiler steam", "industrial heat pump high temperature"]
    assert "geothermal" not in " ".join(spec["notes"]).lower()
    with pytest.raises(ChartRenderError, match="no technology-data row"):
        _render(
            record, family="industry_steam", technologies=["geothermal industry heat"]
        )
