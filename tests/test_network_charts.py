"""The app-drawn network figures: payloads built off a record, no sandbox.

Each builder is exercised on a small sited network written as a record, unsolved
and solved, and its payload is pushed through the figure template it is drawn
with, so a builder cannot drift from what the template accepts.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.kernel.record_views import has_results
from pypsa_app.backend.services.agent.figure_templates import draw, draw_with_notes
from pypsa_app.backend.services.agent.network_charts import (
    ChartDataError,
    _carrier_costs,
    _drop_small,
    _flow_edges,
    _sankey_links,
    _scope_flows,
    capacity_bars_data,
    capacity_compare_data,
    capacity_map_data,
    conversion_graph_data,
    cost_bars_data,
    cost_compare_data,
    cost_treemap_data,
    dispatch_data,
    energy_flows_data,
    sector_of,
)
from pypsa_app.backend.services.statistics.geo import UnknownBusCarrierError
from tests.helpers.networks import solved

if TYPE_CHECKING:
    from pathlib import Path


def _sited_network(periods: int = 4, freq: str = "h") -> pypsa.Network:
    """AC buses a0..a2 with coordinates, an H2 bus, transmission and conversion."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=periods, freq=freq))
    n.add(
        "Carrier",
        [
            "AC",
            "H2",
            "AC line",
            "DC",
            "electrolysis",
            "wind",
            "gas",
            "battery",
            "hydrogen storage",
            "H2 pipeline",
            "electricity",
            "H2 demand",
        ],
    )
    for i in range(3):
        n.add("Bus", f"a{i}", carrier="AC", x=float(i), y=float(i), location=f"a{i}")
    # An out-of-range x stands for a missing coordinate: a NaN one is stored
    # as the default 0.0 by the record, so cannot survive the round trip.
    n.add("Bus", "nowhere", carrier="AC", x=500.0, y=0.0, location="nowhere")
    n.add("Bus", ["h0", "h1"], carrier="H2", location=["a0", "a1"])
    n.add(
        "Line",
        "line1",
        bus0="a0",
        bus1="a1",
        s_nom=100.0,
        carrier="AC line",
        x=0.1,
        r=0.01,
    )
    n.add(
        "Line",
        "line2",
        bus0="a1",
        bus1="a2",
        s_nom=100.0,
        carrier="AC line",
        x=0.1,
        r=0.01,
    )
    n.add("Link", "dc1", bus0="a0", bus1="a2", carrier="DC", p_nom=20.0)
    n.add(
        "Link",
        "electro1",
        bus0="a0",
        bus1="h0",
        carrier="electrolysis",
        p_nom=10.0,
        efficiency=0.7,
        marginal_cost=0.0,
    )
    n.add("Link", "pipeline1", bus0="h0", bus1="h1", carrier="H2 pipeline", p_nom=12.0)
    n.add(
        "Generator",
        "wind1",
        bus="a0",
        carrier="wind",
        p_nom=50.0,
        marginal_cost=1.0,
        capital_cost=2e6,
        p_max_pu=pd.Series(([0.9, 0.2] * periods)[:periods], index=n.snapshots),
    )
    n.add(
        "Generator",
        "gas1",
        bus="a1",
        carrier="gas",
        p_nom=60.0,
        marginal_cost=50.0,
        capital_cost=1e6,
    )
    n.add(
        "Generator", "gas2", bus="nowhere", carrier="gas", p_nom=5.0, marginal_cost=50.0
    )
    n.add(
        "StorageUnit",
        "batt1",
        bus="a2",
        carrier="battery",
        p_nom=15.0,
        max_hours=2.0,
        marginal_cost=0.1,
    )
    n.add("Store", "store1", bus="h0", carrier="hydrogen storage", e_nom=8.0)
    n.add("Load", "load1", bus="a1", carrier="electricity", p_set=40.0)
    n.add("Load", "h2load", bus="h1", carrier="H2 demand", p_set=2.0)
    return n


def _variant_network() -> pypsa.Network:
    """The sited network with more wind, no battery and solar instead: what a
    second scenario of the same study looks like beside the first."""
    n = _sited_network()
    n.generators.loc["wind1", "p_nom"] = 80.0
    n.remove("StorageUnit", "batt1")
    n.add("Carrier", "solar")
    n.add(
        "Generator",
        "solar1",
        bus="a2",
        carrier="solar",
        p_nom=30.0,
        marginal_cost=0.5,
        capital_cost=1.5e6,
        p_max_pu=pd.Series(([0.5, 0.0] * 4)[:4], index=n.snapshots),
    )
    return n


@pytest.fixture
def unsolved(tmp_path: Path) -> Path:
    path = tmp_path / "unsolved"
    write_network_record(_sited_network(), path)
    return path


@pytest.fixture
def solved_record(tmp_path: Path) -> Path:
    path = tmp_path / "solved"
    write_network_record(solved(_sited_network()), path)
    return path


@pytest.fixture
def unsolved_variant(tmp_path: Path) -> Path:
    path = tmp_path / "unsolved-variant"
    write_network_record(_variant_network(), path)
    return path


@pytest.fixture
def solved_variant(tmp_path: Path) -> Path:
    path = tmp_path / "solved-variant"
    write_network_record(solved(_variant_network()), path)
    return path


# --- sectors --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("carrier", "sector"),
    [
        ("AC", "Power"),
        ("low voltage", "Power"),
        ("H2", "Hydrogen"),
        ("residential rural heat", "Heat"),
        ("gas", "Fuels"),
        ("co2 stored", "Carbon"),
        ("kerosene for aviation", "Transport"),
        ("heat100-200 industry", "Industry"),
        ("heat500+ industry", "Industry"),
        ("low-temperature heat for industry", "Industry"),
        ("cement heat", "Industry"),
        ("steel", "Industry"),
        ("hbi", "Industry"),
        ("DRI reduction agent", "Industry"),
        ("clinker", "Industry"),
        ("cement emission", "Carbon"),
        ("BOF emission", "Carbon"),
        ("LNG", "Fuels"),
        ("waste", "Fuels"),
        ("shipping", "Transport"),
        ("mystery", None),
    ],
)
def test_sector_of_reads_the_bus_carrier_name(carrier: str, sector: str | None) -> None:
    assert sector_of(carrier) == sector


# --- conversion graph -----------------------------------------------------------


def test_conversion_graph_lists_converters_and_skips_transmission(
    unsolved: Path,
) -> None:
    payload = conversion_graph_data(unsolved)

    assert payload.data["buses"] == ["AC", "H2"]
    assert {"name": "wind", "bus": "AC"} in payload.data["generators"]
    assert {"name": "gas", "bus": "AC"} in payload.data["generators"]
    assert {"name": "hydrogen storage", "bus": "H2"} in payload.data["storage"]
    assert {"name": "battery", "bus": "AC"} in payload.data["storage"]
    assert payload.data["links"] == [
        {"name": "electrolysis", "inputs": ["AC"], "outputs": ["H2"]}
    ]
    assert payload.data["sectors"] == {"AC": "Power", "H2": "Hydrogen"}
    assert "DC" in payload.notes[0]
    assert "H2 pipeline" in payload.notes[0]
    assert payload.summary["counts"]["links"] == 1
    draw("conversion_graph", payload.data)


# --- capacity -------------------------------------------------------------------


def test_capacity_map_folds_locations_and_drops_the_uncoordinated_bus(
    unsolved: Path,
) -> None:
    payload = capacity_map_data(unsolved, None, "installed")

    names = [b["name"] for b in payload.data["buses"]]
    assert names == ["a0", "a1", "a2"]
    a0 = next(b for b in payload.data["buses"] if b["name"] == "a0")
    assert a0 == {"name": "a0", "lon": 0.0, "lat": 0.0, "capacity": {"wind": 0.05}}
    assert payload.summary["bus_carrier"] == "AC"
    assert payload.summary["totals_gw"]["gas"] == pytest.approx(0.06)
    assert payload.notes == ["1 location(s) without coordinates left off the map"]
    draw("capacity_map", payload.data)


def test_capacity_map_refuses_the_optimal_quantity_unsolved(unsolved: Path) -> None:
    with pytest.raises(ChartDataError, match="not solved"):
        capacity_map_data(unsolved, None, "optimal")


def test_capacity_bars_match_pypsa_and_drop_transmission(unsolved: Path) -> None:
    payload = capacity_bars_data(unsolved, None, "installed")

    assert payload.data["unit"] == "GW"
    assert payload.data["categories"][0] == "gas"
    by = dict(
        zip(payload.data["categories"], payload.data["series"][0]["data"], strict=True)
    )
    assert by["gas"] == pytest.approx(0.065)
    assert by["wind"] == pytest.approx(0.05)
    assert "AC line" not in by
    assert "DC" not in by
    assert len(payload.data["series"]) == 1
    draw("grouped_bars", payload.data)


def test_capacity_bars_add_the_optimal_series_once_solved(solved_record: Path) -> None:
    assert has_results(solved_record)

    payload = capacity_bars_data(solved_record, None, "optimal")

    assert [s["name"] for s in payload.data["series"]] == [
        "brownfield",
        "model investment",
    ]
    assert "model_investment_gw" in payload.summary
    assert payload.data["colour_by"] == "category"
    figure = draw("grouped_bars", payload.data)
    # Every bar in its carrier's colour, the two series told apart by shading.
    assert all(s["colorBy"] == "data" for s in figure["option"]["series"])
    shades = [s["itemStyle"]["opacity"] for s in figure["option"]["series"]]
    assert shades == [1.0, 0.35]


# --- flows, dispatch and cost ---------------------------------------------------


def test_energy_flows_are_a_dag_from_the_balance(solved_record: Path) -> None:
    payload = energy_flows_data(solved_record)

    links = payload.data["links"]
    assert all(link["value"] >= 0 for link in links)
    sources = {link["source"] for link in links}
    assert {"wind", "gas"} & sources
    assert any(link["target"] == "electricity" for link in links)
    assert any(link["source"] == "electricity" for link in links)
    assert "electricity" in payload.summary["supply_twh"]
    draw("sankey", payload.data)


def test_energy_flows_refuse_an_unsolved_network(unsolved: Path) -> None:
    with pytest.raises(ChartDataError, match="not solved"):
        energy_flows_data(unsolved)


def test_dispatch_splits_supply_and_withdrawal(solved_record: Path) -> None:
    payload = dispatch_data(solved_record, None, None)

    assert len(payload.data["snapshots"]) == 4
    assert "gas" in payload.data["supply"] or "wind" in payload.data["supply"]
    assert "electricity" in payload.data["withdrawal"]
    assert payload.summary["snapshots"] == 4
    assert payload.notes == []
    draw("energy_balance", payload.data)


def test_dispatch_names_the_slivers_the_chart_leaves_out(solved_record: Path) -> None:
    payload = dispatch_data(solved_record, None, None)

    left_out = payload.summary["left_out"]
    assert set(left_out) == {"supply", "withdrawal"}
    # Whatever the template drops is exactly what the summary names.
    drawn = draw_with_notes("energy_balance", payload.data)
    drawn_names = {s["name"] for s in drawn.figure["option"]["series"]}
    for side in ("supply", "withdrawal"):
        assert not set(left_out[side]) & drawn_names
        assert set(payload.data[side]) - set(left_out[side]) <= drawn_names


def test_dispatch_resamples_a_long_year_on_its_own(tmp_path: Path) -> None:
    path = tmp_path / "long"
    write_network_record(solved(_sited_network(periods=4400)), path)

    payload = dispatch_data(path, None, None)

    assert len(payload.data["snapshots"]) <= 4000
    assert payload.notes == ["time axis resampled to 3h means"]


def test_cost_treemap_sectors_each_carrier(solved_record: Path) -> None:
    payload = cost_treemap_data(solved_record)

    names = {item["name"] for item in payload.data["items"]}
    assert "gas" in names
    gas = next(item for item in payload.data["items"] if item["name"] == "gas")
    assert gas["sector"] == "Power"
    # gas1: 60 MW at 1e6 EUR/MW plus its dispatch at 50 EUR/MWh.
    assert gas["value"] == pytest.approx(0.06, abs=0.01)
    assert payload.summary["total_bn_eur"] > 0.1
    draw("cost_treemap", payload.data)


def test_cost_bars_keep_every_carrier_of_size_apart(solved_record: Path) -> None:
    payload = cost_bars_data(solved_record, "my study")

    assert payload.data["scenarios"] == ["my study"]
    components = payload.data["components"]
    names = [c["name"] for c in components]
    assert "gas" in names
    # Biggest first, one value per component, a fold-up only for slivers.
    values = [abs(c["data"][0]) for c in components if c["name"] != "other"]
    assert values == sorted(values, reverse=True)
    other = [c for c in components if c["name"] == "other"]
    total = sum(abs(c["data"][0]) for c in components)
    assert not other or abs(other[0]["data"][0]) < 0.05 * total
    assert payload.summary["total_bn_eur"] > 0.1
    # The summary names what folded, and only that.
    folded = payload.summary["other_carriers"]
    assert bool(folded) == bool(other)
    assert not set(folded) & set(names)
    draw("cost_breakdown", payload.data)


def test_cost_bars_report_capex_and_opex_apart(solved_record: Path) -> None:
    payload = cost_bars_data(solved_record, "my study")

    summary = payload.summary
    costs = _carrier_costs(solved_record)
    assert summary["capex_bn_eur"] > 0
    # Four hours of dispatch at tens of EUR/MWh round to nothing in bn, but
    # the halves are the unrounded cost's own.
    assert sum(costs.opex.values()) > 0
    assert summary["opex_bn_eur"] == pytest.approx(sum(costs.opex.values()), abs=1e-3)
    assert summary["capex_bn_eur"] + summary["opex_bn_eur"] == pytest.approx(
        summary["total_bn_eur"], abs=2e-3
    )
    assert summary["basis"].startswith("capex plus opex over the 4 stored snapshots")
    assert "no snapshot weightings" in summary["basis"]


def test_cost_scales_capex_and_opex_over_the_same_hours(tmp_path: Path) -> None:
    """The record holds no weightings, so the snapshot spacing stands in for
    them on both halves: a record sampled every 365 h dispatches 365 times
    the energy of an hourly one of the same length, and an overnight cost's
    annuity spans the same 365 times more years (a `capital_cost` is annual
    as given, so it stays). Same LP either way, so the ratios are exact."""
    for freq, name in (("h", "hourly"), ("365h", "sampled")):
        n = _sited_network(periods=24, freq=freq)
        n.generators.loc["gas1", "capital_cost"] = 0.0
        n.generators.loc["gas1", "overnight_cost"] = 1e6
        n.generators.loc["gas1", "lifetime"] = 20.0
        n.generators.loc["gas1", "discount_rate"] = 0.05
        write_network_record(solved(n), tmp_path / name)

    hourly = _carrier_costs(tmp_path / "hourly")
    sampled = _carrier_costs(tmp_path / "sampled")

    assert hourly.hours == 1.0
    assert sampled.hours == 365.0
    assert sum(sampled.opex.values()) == pytest.approx(
        365 * sum(hourly.opex.values()), rel=1e-6
    )
    assert sampled.capex["gas"] == pytest.approx(365 * hourly.capex["gas"], rel=1e-6)
    assert sampled.capex["wind"] == pytest.approx(hourly.capex["wind"], rel=1e-6)
    assert "365" in cost_bars_data(tmp_path / "sampled", "y").summary["basis"]


def test_cost_bars_refuse_an_unsolved_network(unsolved: Path) -> None:
    with pytest.raises(ChartDataError):
        cost_bars_data(unsolved, "unsolved")


# --- comparisons across networks ------------------------------------------------


def test_capacity_compare_lines_up_carriers_across_networks(
    solved_record: Path, solved_variant: Path
) -> None:
    payload = capacity_compare_data(
        [(solved_record, "base"), (solved_variant, "more wind")], None, "installed"
    )

    categories = payload.data["categories"]
    # The reference's carriers lead, by its own value; solar, which only the
    # variant holds, comes after them.
    assert categories[:3] == ["gas", "wind", "battery"]
    assert categories[-1] == "solar"
    series = {
        s["name"]: dict(zip(categories, s["data"], strict=True))
        for s in payload.data["series"]
    }
    assert list(series) == ["base", "more wind"]
    assert series["base"]["solar"] == 0
    assert series["more wind"]["battery"] == 0
    assert series["more wind"]["wind"] - series["base"]["wind"] == pytest.approx(0.03)
    assert payload.summary["reference"] == "base"
    assert payload.summary["deltas_gw"]["more wind"]["wind"] == pytest.approx(0.03)
    assert set(payload.summary["totals_gw"]) == {"base", "more wind"}
    draw("grouped_bars", payload.data)


def test_capacity_compare_refuses_optimal_with_an_unsolved_member(
    solved_record: Path, unsolved_variant: Path
) -> None:
    with pytest.raises(ChartDataError, match="more wind"):
        capacity_compare_data(
            [(solved_record, "base"), (unsolved_variant, "more wind")], None, "optimal"
        )


def test_capacity_compare_names_the_network_missing_a_bus_carrier(
    solved_record: Path, solved_variant: Path
) -> None:
    with pytest.raises(ChartDataError, match="base has no heat buses"):
        capacity_compare_data(
            [(solved_record, "base"), (solved_variant, "more wind")],
            "heat",
            "installed",
        )


def test_cost_compare_keeps_a_carrier_of_size_in_any_network(
    solved_record: Path, solved_variant: Path
) -> None:
    payload = cost_compare_data(
        [(solved_record, "base"), (solved_variant, "more wind")]
    )

    assert payload.data["scenarios"] == ["base", "more wind"]
    components = {c["name"]: c["data"] for c in payload.data["components"]}
    assert all(len(values) == 2 for values in components.values())
    # Solar costs only the variant; it is kept apart and reads zero for the base.
    assert components["solar"][0] == 0
    assert components["solar"][1] > 0
    assert components["gas"][0] > 0
    totals = payload.summary["totals_bn_eur"]
    assert totals["base"] > 0
    assert totals["more wind"] > 0
    assert payload.summary["reference"] == "base"
    assert payload.summary["deltas_bn_eur"]["more wind"] == pytest.approx(
        totals["more wind"] - totals["base"], abs=1e-3
    )
    assert not set(payload.summary["other_carriers"]) & set(components)
    draw("cost_breakdown", payload.data)


def test_cost_compare_refuses_an_unsolved_member(
    solved_record: Path, unsolved_variant: Path
) -> None:
    with pytest.raises(ChartDataError, match="more wind"):
        cost_compare_data([(solved_record, "base"), (unsolved_variant, "more wind")])


def test_flow_edges_name_a_bus_own_members_by_their_role() -> None:
    twh = 1e6
    balance = pd.Series(
        {
            # The fossil gas generator next to biogas: the bus's own supply.
            ("Generator", "gas", "gas"): 2 * twh,
            ("Link", "gas", "biogas to gas"): 1 * twh,
            # Uranium fed by nothing but itself: the bus is the source.
            ("Generator", "uranium", "uranium"): 3 * twh,
            ("Link", "uranium", "nuclear"): -3 * twh,
            # pypsa-eur's `land transport oil` link feeds the bus of its name.
            ("Link", "oil", "land transport oil"): -5 * twh,
            ("Link", "land transport oil", "land transport oil"): 5 * twh,
            ("Load", "land transport oil", "land transport oil"): -5 * twh,
            # A distribution link between two electricity carriers: net losses.
            ("Link", "AC", "electricity distribution grid"): -10 * twh,
            ("Link", "low voltage", "electricity distribution grid"): 9.7 * twh,
            # A store's half.
            ("Store", "battery", "battery"): 0.5 * twh,
        }
    )
    balance.index = balance.index.set_names(["component", "bus_carrier", "carrier"])

    flows, supply = _flow_edges(balance)

    assert {edge: round(v, 6) for edge, v in flows.items()} == {
        ("gas supply", "gas"): 2.0,
        ("biogas to gas", "gas"): 1.0,
        ("uranium", "nuclear"): 3.0,
        ("oil", "land transport oil"): 5.0,
        ("land transport oil", "land transport oil load"): 5.0,
        ("electricity", "electricity distribution grid losses"): 0.3,
        ("battery discharging", "battery"): 0.5,
    }
    assert supply == pytest.approx(
        {"gas": 3.0, "uranium": 3.0, "land transport oil": 5.0, "battery": 0.5}
    )


def test_sankey_links_draw_a_broken_loop_as_a_return() -> None:
    edges = {
        ("wind", "electricity"): 100.0,
        ("electricity", "electricity load"): 91.0,
        ("electricity", "battery charger"): 10.0,
        ("battery charger", "battery"): 9.5,
        ("battery", "battery discharger"): 9.5,
        ("battery discharger", "electricity"): 9.0,
        ("electricity", "a wisp"): 0.01,
    }
    supply = {"electricity": 109.0, "battery": 9.5}

    kept, links, notes = _sankey_links(edges, supply)

    assert ("battery discharger", "electricity") not in kept
    assert kept["battery discharger", "back to electricity"] == 9.0
    assert ("electricity", "a wisp") not in kept
    assert links[0] == {"source": "wind", "target": "electricity", "value": 100.0}
    assert notes == [
        "1 flows under 0.5% of their bus's supply left out (0.01 TWh)",
        (
            "loop broken at battery discharger -> electricity, drawn as "
            "'back to electricity'"
        ),
    ]


def _mass_bus_network() -> pypsa.Network:
    """A CCGT venting into a co2 bus in tonnes."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["gas", "AC", "co2", "CCGT", "electricity"])
    # Bus and member names apart from carrier names: the record suffixes a clash.
    n.add("Bus", "EU gas", carrier="gas", unit="MWh_LHV")
    n.add("Bus", "a", carrier="AC", unit="MWh_el")
    n.add("Bus", "atmosphere", carrier="co2", unit="t_co2")
    n.add(
        "Generator",
        "gas well",
        bus="EU gas",
        carrier="gas",
        p_nom=5e4,
        marginal_cost=10.0,
    )
    n.add(
        "Link",
        "ccgt",
        bus0="EU gas",
        bus1="a",
        bus2="atmosphere",
        carrier="CCGT",
        p_nom=5e4,
        efficiency=0.5,
        efficiency2=0.2,
    )
    n.add("Store", "co2 stock", bus="atmosphere", carrier="co2", e_nom=1e9)
    n.add("Load", "demand", bus="a", carrier="electricity", p_set=2e4)
    return n


def test_energy_flows_leave_mass_buses_out(tmp_path: Path) -> None:
    path = tmp_path / "ccgt"
    write_network_record(solved(_mass_bus_network()), path)

    payload = energy_flows_data(path)

    edges = {
        (link["source"], link["target"]): link["value"]
        for link in payload.data["links"]
    }
    assert edges == {
        ("gas", "CCGT"): pytest.approx(0.08),
        ("CCGT", "electricity"): pytest.approx(0.04),
        ("electricity", "electricity load"): pytest.approx(0.04),
    }
    assert payload.notes[0] == "mass carriers left out, not energy: co2 (t_co2)"
    draw("sankey", payload.data)


def test_capacity_bars_refuse_a_mass_bus(tmp_path: Path) -> None:
    path = tmp_path / "ccgt"
    write_network_record(_mass_bus_network(), path)

    with pytest.raises(ChartDataError, match="mass, not energy"):
        capacity_bars_data(path, "co2", "installed")


def _gas_network() -> pypsa.Network:
    """Gas in the middle of a sector-coupled corner: a fossil well and a
    biogas upgrader supply it, a CCGT, a boiler and an SMR draw from it, and
    a Sabatier paid to run turns the SMR's hydrogen back into gas, so H2 is
    on both sides of the gas bus."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add(
        "Carrier",
        ["gas", "biogas", "AC", "rural heat", "H2", "biogas to gas", "CCGT"],
    )
    n.add("Carrier", ["gas boiler", "SMR", "Sabatier", "electricity", "H2 demand"])
    # Bus and member names apart from carrier names: the record suffixes a clash.
    n.add("Bus", "EU gas", carrier="gas")
    n.add("Bus", "EU biogas", carrier="biogas")
    n.add("Bus", "a", carrier="AC")
    n.add("Bus", "h", carrier="rural heat")
    n.add("Bus", "EU H2", carrier="H2")
    n.add("Generator", "gas well", bus="EU gas", carrier="gas", p_nom=1e5)
    n.generators.loc["gas well", "marginal_cost"] = 10.0
    n.add("Generator", "digester", bus="EU biogas", carrier="biogas", p_nom=1e3)
    n.generators.loc["digester", "marginal_cost"] = 5.0
    n.add(
        "Link",
        "upgrader",
        bus0="EU biogas",
        bus1="EU gas",
        carrier="biogas to gas",
        p_nom=1e3,
        efficiency=1.0,
    )
    n.add("Link", "ccgt", bus0="EU gas", bus1="a", carrier="CCGT", p_nom=1e5)
    n.links.loc["ccgt", "efficiency"] = 0.5
    n.add("Link", "boiler", bus0="EU gas", bus1="h", carrier="gas boiler", p_nom=1e4)
    n.links.loc["boiler", "efficiency"] = 0.9
    n.add("Link", "smr", bus0="EU gas", bus1="EU H2", carrier="SMR", p_nom=1e4)
    n.links.loc["smr", "efficiency"] = 0.7
    n.add(
        "Link",
        "sabatier",
        bus0="EU H2",
        bus1="EU gas",
        carrier="Sabatier",
        p_nom=2e3,
        efficiency=0.8,
        marginal_cost=-50.0,
    )
    n.add("Load", "demand", bus="a", carrier="electricity", p_set=2e4)
    n.add("Load", "heat demand", bus="h", carrier="rural heat", p_set=1e3)
    n.add("Load", "hydrogen demand", bus="EU H2", carrier="H2 demand", p_set=500.0)
    return n


def test_energy_flows_scoped_to_a_carrier_keep_its_neighbourhood_only(
    tmp_path: Path,
) -> None:
    path = tmp_path / "gas"
    write_network_record(solved(_gas_network()), path)

    payload = energy_flows_data(path, "gas")

    edges = {
        (link["source"], link["target"]): link["value"]
        for link in payload.data["links"]
    }
    # Sources and uses with one hop beyond each; the H2 bus, fed by the SMR
    # and feeding the Sabatier, is drawn twice instead of closing a loop.
    # The electricity, heat and hydrogen loads are outside the picture.
    assert set(edges) == {
        ("gas supply", "gas"),
        ("biogas", "biogas to gas"),
        ("biogas to gas", "gas"),
        ("from H2", "Sabatier"),
        ("Sabatier", "gas"),
        ("gas", "CCGT"),
        ("CCGT", "electricity"),
        ("gas", "gas boiler"),
        ("gas boiler", "rural heat"),
        ("gas", "SMR"),
        ("SMR", "to H2"),
    }
    assert edges["gas", "CCGT"] == pytest.approx(0.08)
    assert edges["CCGT", "electricity"] == pytest.approx(0.04)
    assert edges["biogas to gas", "gas"] == pytest.approx(0.002)
    assert edges["from H2", "Sabatier"] == pytest.approx(0.004)
    # Links carry three decimals of a TWh.
    assert edges["Sabatier", "gas"] == pytest.approx(0.0032, abs=5e-4)
    assert edges["SMR", "to H2"] == pytest.approx(0.005)
    assert payload.summary["bus_carrier"] == "gas"
    # What the CCGT, the boiler and the SMR draw over two hours.
    assert payload.summary["supply_twh"] == pytest.approx(0.0894, abs=1e-3)
    assert set(payload.summary["sources"]) == {
        "gas supply",
        "biogas to gas",
        "Sabatier",
    }
    assert set(payload.summary["uses"]) == {"CCGT", "gas boiler", "SMR"}
    assert payload.summary["sources_from"] == {
        "biogas to gas": {"biogas": pytest.approx(0.002)},
        "Sabatier": {"from H2": pytest.approx(0.004)},
    }
    assert payload.summary["uses_into"] == {
        "CCGT": {"electricity": pytest.approx(0.04)},
        "gas boiler": {"rural heat": pytest.approx(0.002)},
        "SMR": {"to H2": pytest.approx(0.005)},
    }
    assert payload.notes[:2] == [
        "scoped to gas: 3 sources, 3 uses, one hop beyond each",
        "H2 is on both sides, drawn as 'from H2' and 'to H2'",
    ]
    draw("sankey", payload.data)

    # The electricity carriers fold into one focus.
    power = energy_flows_data(path, "AC")
    assert power.summary["bus_carrier"] == "electricity"
    assert set(power.summary["sources"]) == {"CCGT"}
    assert set(power.summary["uses"]) == {"electricity load"}
    assert power.summary["sources_from"] == {"CCGT": {"gas": pytest.approx(0.08)}}

    with pytest.raises(UnknownBusCarrierError, match="'heat' has no buses"):
        energy_flows_data(path, "heat")


def test_scope_flows_keep_one_hop_around_the_focus_and_draw_a_shared_bus_twice() -> (
    None
):
    flows = {
        ("gas supply", "gas"): 10.0,
        ("biogas", "biogas to gas"): 2.0,
        ("biogas to gas", "gas"): 2.0,
        ("biogas", "biogas CHP"): 1.0,  # the biogas bus's other use: out
        ("gas store discharging", "gas"): 1.0,
        ("gas", "gas store charging"): 1.2,
        ("gas", "gas for industry"): 3.0,  # a namesake link: the chain ends
        ("gas", "CCGT"): 6.0,
        ("electricity", "CCGT"): 0.1,  # a user's other input: out
        ("CCGT", "electricity"): 3.0,
        ("gas", "SMR"): 2.0,
        ("SMR", "H2"): 1.4,
        ("H2", "Sabatier"): 0.5,
        ("Sabatier", "gas"): 0.4,
        ("electricity", "electricity load"): 3.0,  # beyond the hop: out
        ("onwind", "electricity"): 8.0,
    }

    scoped, twice = _scope_flows(flows, "gas")

    assert twice == ["H2"]
    assert scoped == {
        ("gas supply", "gas"): 10.0,
        ("biogas", "biogas to gas"): 2.0,
        ("biogas to gas", "gas"): 2.0,
        ("gas store discharging", "gas"): 1.0,
        ("gas", "gas store charging"): 1.2,
        ("gas", "gas for industry"): 3.0,
        ("gas", "CCGT"): 6.0,
        ("CCGT", "electricity"): 3.0,
        ("gas", "SMR"): 2.0,
        ("SMR", "to H2"): 1.4,
        ("from H2", "Sabatier"): 0.5,
        ("Sabatier", "gas"): 0.4,
    }
    with pytest.raises(ChartDataError, match="nothing supplies or draws coal"):
        _scope_flows(flows, "coal")


def test_drop_small_measures_every_edge_against_the_floor_when_given() -> None:
    flows = {("a", "bus"): 10.0, ("bus", "b"): 0.06, ("b", "far"): 0.06}
    supply = {"bus": 10.0, "far": 1000.0}

    # By its own bus: b -> far is a sliver of far's supply, bus -> b is not.
    kept, dropped, twh = _drop_small(flows, supply)
    assert set(kept) == {("a", "bus"), ("bus", "b")}
    assert (dropped, twh) == (1, 0.06)
    # By one floor, the focus bus's share: the far hop stays in the picture.
    kept, dropped, _ = _drop_small(flows, supply, floor=0.05)
    assert set(kept) == set(flows)
    assert dropped == 0
    kept, dropped, _ = _drop_small(flows, supply, floor=0.1)
    assert set(kept) == {("a", "bus")}
    assert dropped == 2
