"""The capacity map source: a pie per site, the lines and links between them."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.services.charts.compilers.network_map import (
    Branch,
    float_layout,
    map_window,
)
from pypsa_app.backend.services.charts.definition import FORMS
from pypsa_app.backend.services.charts.inputs import osm
from pypsa_app.backend.services.charts.sources.capacity_map import _buses, sites_of
from pypsa_app.backend.services.charts.spec import ChartRenderError
from recordstats.engine import compute_statistics
from recordstats.query import StatisticsQuery
from recordstats.views import record_sql
from recordstats.vocabulary import StatisticsFilters
from tests.charts.helpers import render_spec
from tests.helpers.networks import sited_network
from tests.helpers.tiles import SyntheticTileStore

if TYPE_CHECKING:
    from pathlib import Path

    from tests.statistics.fixtures import FixtureStore


def render(store: FixtureStore, fixture: str, **params: Any) -> dict[str, Any]:
    f = store.get(fixture)
    return render_spec("capacity_map", params, f.records, f.networks).model_dump()


def sited_record(tmp_path: Path, coordinates: dict[str, tuple[float, float]]) -> Path:
    n = sited_network()
    for bus, (x, y) in coordinates.items():
        n.buses.loc[bus, ["x", "y"]] = (x, y)
    return write(n, tmp_path)


def write(n: pypsa.Network, tmp_path: Path) -> Path:
    record = tmp_path / str(uuid.uuid4())
    write_network_record(n, record)
    return record


def draw(record: Path, **params: Any) -> dict[str, Any]:
    return render_spec("capacity_map", params, [record], ["n"]).model_dump()


def pies(spec: dict[str, Any]) -> dict[str, dict[str, float]]:
    return {
        s["name"]: {d["name"]: d["value"] for d in s["data"]}
        for s in spec["option"]["series"]
        if s["type"] == "pie"
    }


def strokes(spec: dict[str, Any], role: str) -> list[dict[str, Any]]:
    return [
        item
        for s in spec["option"]["series"]
        if s.get("mapRole") == role and s["type"] == "lines"
        for item in s["data"]
    ]


def site_map(record: Path) -> tuple[dict[str, str], dict[str, Any]]:
    with record_sql(record) as sql:
        site_of, position, _ = sites_of(_buses(sql))
    return site_of, position


def test_registered_with_one_network() -> None:
    assert FORMS["capacity_map"]["capacity_map"].max_networks == 1


@pytest.mark.parametrize("metric", ["optimal_capacity", "installed_capacity"])
@pytest.mark.parametrize("fixture", ["ac_dc_meshed", "scigrid_de"])
def test_pie_sums_equal_engine_capacity_per_site(
    stats_fixtures: FixtureStore, fixture: str, metric: str
) -> None:
    f = stats_fixtures.get(fixture)
    frame = compute_statistics(
        StatisticsQuery(
            metric=metric,
            networks=f.networks,
            groupby=["bus"],
            filters=StatisticsFilters(components=["Generator", "StorageUnit"]),
        ),
        f.records,
    ).frame
    site_of, position = site_map(f.records[0])
    frame = frame[frame["value"] > 0]
    expected = frame.groupby(frame["bus"].map(site_of))["value"].sum()
    placed = {s for s, p in position.items() if p is not None}
    spec = render(stats_fixtures, fixture, metric=metric)
    drawn = {site: sum(p.values()) for site, p in pies(spec).items()}
    assert set(drawn) == set(expected.index) & placed
    for site, total in drawn.items():
        assert total == pytest.approx(expected[site], rel=1e-9)
    assert spec["unit"]


def test_pies_carry_no_line_capacity(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("ac_dc_meshed")
    gen_carriers = set(
        compute_statistics(
            StatisticsQuery(
                metric="installed_capacity",
                networks=f.networks,
                groupby=["carrier"],
                filters=StatisticsFilters(components=["Generator", "StorageUnit"]),
            ),
            f.records,
        ).frame["carrier"]
    )
    spec = render(stats_fixtures, "ac_dc_meshed", metric="installed_capacity")
    slices = {c for p in pies(spec).values() for c in p}
    assert slices <= gen_carriers
    # the lines are strokes between the sites instead
    assert strokes(spec, "gridLine")


def test_color_keys_on_a_bare_land_window(stats_fixtures: FixtureStore) -> None:
    spec = render(stats_fixtures, "ac_dc_meshed")
    for series in spec["option"]["series"]:
        if series["type"] != "pie":
            continue
        assert series["coordinateSystem"] == "geo"
        for item in series["data"]:
            assert item["colorKey"]["value"] == item["name"]
    # no tile server in the suite: the window is plain land, nothing noted
    [ground] = spec["option"]["geo"]
    assert ground["map"] == "outline"
    assert spec["maps"]["outline"]["features"]
    assert osm.OFFLINE_NOTE not in spec["notes"]
    assert spec["option"]["windowAspect"] > 0


def test_carrier_param_filters_slices(stats_fixtures: FixtureStore) -> None:
    full = pies(render(stats_fixtures, "ac_dc_meshed"))
    carrier = next(iter(next(iter(full.values()))))
    only = pies(render(stats_fixtures, "ac_dc_meshed", carrier=[carrier]))
    assert only
    assert all(set(p) == {carrier} for p in only.values())


def test_sites_without_coordinates_are_noted(tmp_path: Path) -> None:
    spec = draw(
        sited_record(tmp_path, {"a0": (10.0, 50.0)}), metric="installed_capacity"
    )
    assert set(pies(spec)) == {"a0"}  # a2 holds a storage unit but sits nowhere
    assert any("have no coordinates" in n for n in spec["notes"])


def test_a_network_without_coordinates_floats(tmp_path: Path) -> None:
    spec = draw(sited_record(tmp_path, {}), metric="installed_capacity")
    assert set(pies(spec)) == {"a0", "a2"}
    [ground] = spec["option"]["geo"]
    assert ground["itemStyle"]["areaColor"] == "rgba(0,0,0,0)"
    labels = next(s for s in spec["option"]["series"] if s.get("mapRole") == "place")
    assert {d["name"] for d in labels["data"]} == {"a0", "a1", "a2", "h0", "h1"}
    assert any("laid out by their connections" in n for n in spec["notes"])
    # every bus is a node; the converters join the AC and H2 sites
    assert strokes(spec, "gridLink")


def test_unplaced_buses_at_the_origin_float(stats_fixtures: FixtureStore) -> None:
    # storage_hvdc leaves every bus at pypsa's default 0, 0
    spec = render(stats_fixtures, "storage_hvdc")
    assert pies(spec)
    assert any("no coordinates" in n for n in spec["notes"])


def test_unknown_param_is_refused(stats_fixtures: FixtureStore) -> None:
    with pytest.raises(ChartRenderError, match="metric"):
        render(stats_fixtures, "ac_dc_meshed", metric="nope")


def test_stores_are_not_sliced_and_are_noted(tmp_path: Path) -> None:
    record = sited_record(
        tmp_path, {"a0": (10.0, 50.0), "a2": (11.0, 51.0), "h0": (12.0, 52.0)}
    )
    spec = draw(record, metric="installed_capacity")
    slices = {c for p in pies(spec).values() for c in p}
    assert "hydrogen storage" not in slices
    assert "h0" not in pies(spec)
    assert any("store" in n and "left out" in n for n in spec["notes"])


def test_an_unsolved_network_draws_its_installed_capacity(tmp_path: Path) -> None:
    spec = draw(sited_record(tmp_path, {"a0": (10.0, 50.0), "a2": (11.0, 51.0)}))
    assert pies(spec)["a0"] == {"wind": 10.0}
    assert any("not solved" in n for n in spec["notes"])


def _colocated() -> pypsa.Network:
    """Two places; at the first an AC, a gas and a heat bus, the heat bus a
    hair off; a gas boiler within the place and a line between the places."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "gas", "heat", "wind", "gas boiler", "OCGT", "AC line"])
    n.add("Bus", "DE0", carrier="AC", x=10.0, y=50.0, location="DE0")
    n.add("Bus", "DE0 gas", carrier="gas", x=10.0, y=50.0, location="DE0")
    n.add("Bus", "DE0 heat", carrier="heat", x=10.1, y=50.1, location="DE0")
    n.add("Bus", "DE1", carrier="AC", x=12.0, y=52.0)
    n.add("Bus", "DE1 gas", carrier="gas", x=12.0, y=52.0)
    n.add("Generator", "wind0", bus="DE0", carrier="wind", p_nom=10.0)
    n.add("Generator", "gas0", bus="DE0 gas", carrier="gas", p_nom=4.0)
    n.add("Generator", "wind1", bus="DE1", carrier="wind", p_nom=3.0)
    n.add(
        "Link",
        "boiler",
        bus0="DE0 gas",
        bus1="DE0 heat",
        carrier="gas boiler",
        p_nom=2.0,
    )
    n.add("Link", "ocgt", bus0="DE1 gas", bus1="DE1", carrier="OCGT", p_nom=2.0)
    n.add("Line", "l", bus0="DE0", bus1="DE1", carrier="AC line", s_nom=50.0, x=0.1)
    return n


def test_buses_at_one_place_are_one_pie(tmp_path: Path) -> None:
    spec = draw(write(_colocated(), tmp_path), metric="installed_capacity")
    # DE0 by its location, DE1 by its coordinates (named after its first
    # bus); the gas bus's supply is fuel, not a power plant
    assert pies(spec) == {"DE0": {"wind": 10.0}, "DE1": {"wind": 3.0}}
    assert any("power sector" in note for note in spec["notes"])
    [line] = strokes(spec, "gridLine")
    assert line["coords"] == [[10.0, 50.0], [12.0, 52.0]]
    # the boiler and the OCGT convert within a place: no link is drawn
    assert not strokes(spec, "gridLink")


def _with_hub() -> pypsa.Network:
    """The two places and pypsa-eur's `EU` hub parked off Brittany: a gas
    pipeline from the hub to DE0, an oil supply at the hub, and a Fischer-
    Tropsch plant at DE1 feeding the hub's oil bus."""
    n = _colocated()
    n.add("Carrier", ["co2", "gas pipeline", "oil", "Fischer-Tropsch", "oil primary"])
    n.add("Bus", "EU gas", carrier="gas", x=-5.5, y=46.0, location="EU")
    n.add("Bus", "EU oil", carrier="oil", x=-5.5, y=46.0, location="EU")
    n.add("Generator", "oil supply", bus="EU oil", carrier="oil primary", p_nom=100.0)
    n.add(
        "Link", "pipe", bus0="EU gas", bus1="DE0 gas", carrier="gas pipeline", p_nom=9.0
    )
    n.add("Link", "ft", bus0="DE1", bus1="EU oil", carrier="Fischer-Tropsch", p_nom=7.0)
    # the hub's oil delivered to a load at DE0: free to build, unbounded
    n.add("Carrier", ["land transport oil"])
    n.add("Bus", "DE0 transport", carrier="land transport oil", location="DE0")
    n.add("Load", "cars", bus="DE0 transport", p_set=1.0)
    n.add(
        "Link",
        "oil to cars",
        bus0="EU oil",
        bus1="DE0 transport",
        carrier="land transport oil",
        p_nom_extendable=True,
        capital_cost=0.0,
    )
    return n


def test_a_hub_without_a_power_bus_is_no_place(tmp_path: Path) -> None:
    spec = draw(write(_with_hub(), tmp_path), metric="installed_capacity")
    assert "EU" not in pies(spec)
    assert not strokes(spec, "gridLink")
    assert any("without a power bus" in note for note in spec["notes"])


def test_a_hub_is_no_place_in_the_sector_reading_either(tmp_path: Path) -> None:
    spec = draw(
        write(_with_hub(), tmp_path), metric="installed_capacity", sector=["all"]
    )
    # no pie off Brittany, no pipeline or plant drawn out to it; the
    # Fischer-Tropsch plant converts power into the hub's oil and is sliced
    # at DE1, its placed end; the free oil delivery to the cars at DE0 is
    # accounting, not plant
    assert pies(spec) == {
        "DE0": {"wind": 10.0, "gas boiler": 2.0},
        "DE1": {"wind": 3.0, "OCGT": 2.0, "Fischer-Tropsch": 7.0},
    }
    assert not strokes(spec, "gridLink")
    assert any("without a power bus" in note for note in spec["notes"])
    assert all(
        point[0] > 0 for line in strokes(spec, "gridLine") for point in line["coords"]
    )


def test_sectors_asked_slice_the_converters_within_a_site(tmp_path: Path) -> None:
    record = write(_colocated(), tmp_path)
    spec = draw(record, metric="installed_capacity", sector=["all"])
    # the boiler at DE0 and the OCGT at DE1 convert within their site and are
    # sliced at their input rating; the gas bus's supply is a fuel balance
    assert pies(spec) == {
        "DE0": {"wind": 10.0, "gas boiler": 2.0},
        "DE1": {"wind": 3.0, "OCGT": 2.0},
    }
    assert any("every sector" in note for note in spec["notes"])
    heat = draw(record, metric="installed_capacity", sector=["Heat"])
    assert pies(heat) == {"DE0": {"gas boiler": 2.0}}
    assert any("Heat sector" in note for note in heat["notes"])
    with pytest.raises(ChartRenderError, match="no sector 'Plumbing'"):
        draw(record, sector=["Plumbing"])


def test_a_process_balance_on_a_mass_bus_is_no_converter(tmp_path: Path) -> None:
    n = _colocated()
    n.add("Carrier", ["co2", "co2 stored", "co2 sequestered", "DAC"])
    n.add("Bus", "DE0 co2 stored", carrier="co2 stored", unit="t_co2", location="DE0")
    n.add("Bus", "co2 atmosphere", carrier="co2", unit="t_co2", location="EU")
    n.add(
        "Link",
        "sequester",
        bus0="DE0 co2 stored",
        bus1="co2 atmosphere",
        carrier="co2 sequestered",
        p_nom=1e6,
    )
    n.add("Link", "dac", bus0="DE0", bus1="DE0 co2 stored", carrier="DAC", p_nom=5.0)
    n.add("Carrier", ["low voltage", "electricity distribution grid"])
    n.add("Bus", "DE0 low voltage", carrier="low voltage", location="DE0")
    n.add(
        "Link",
        "grid",
        bus0="DE0",
        bus1="DE0 low voltage",
        carrier="electricity distribution grid",
        p_nom=40.0,
    )
    spec = draw(write(n, tmp_path), metric="installed_capacity", sector=["all"])
    de0 = pies(spec)["DE0"]
    # the tonnes a year through the storage are a balance, not a plant, and
    # the distribution grid is wiring within the power sector; the capture
    # plant fed from the power bus is a plant
    assert "co2 sequestered" not in de0
    assert "electricity distribution grid" not in de0
    assert de0["DAC"] == 5.0


def test_a_pipeline_of_a_sector_asked_for_is_a_branch(tmp_path: Path) -> None:
    n = _colocated()
    n.add("Carrier", ["gas pipeline"])
    n.add(
        "Link",
        "pipe",
        bus0="DE1 gas",
        bus1="DE0 gas",
        carrier="gas pipeline",
        p_nom=9.0,
    )
    record = write(n, tmp_path)
    assert not strokes(draw(record, metric="installed_capacity"), "gridLink")
    [pipe] = strokes(
        draw(record, metric="installed_capacity", sector=["all"]), "gridLink"
    )
    # bent off the AC line between the same places; its ends are the sites
    assert sorted([pipe["coords"][0], pipe["coords"][-1]]) == [
        [10.0, 50.0],
        [12.0, 52.0],
    ]
    # the power sector alone draws no gas pipeline
    assert not strokes(
        draw(record, metric="installed_capacity", sector=["Power"]), "gridLink"
    )


def test_expanded_capacity_is_what_the_solve_added(
    stats_fixtures: FixtureStore,
) -> None:
    optimal = pies(render(stats_fixtures, "ac_dc_meshed", metric="optimal_capacity"))
    expanded = pies(render(stats_fixtures, "ac_dc_meshed", metric="expanded_capacity"))
    for site, slices in expanded.items():
        for carrier, value in slices.items():
            assert 0 < value <= optimal[site][carrier] + 1e-9


def test_two_locations_at_one_point_are_one_site(tmp_path: Path) -> None:
    n = _colocated()
    n.buses.loc["DE0 heat", ["x", "y", "location"]] = (10.0, 50.0, "DE0 heat site")
    with record_sql(write(n, tmp_path)) as sql:
        site_of, _, _ = sites_of(_buses(sql))
    assert site_of["DE0 heat"] == site_of["DE0"]


def test_load_shedding_is_no_capacity(tmp_path: Path) -> None:
    n = _colocated()
    n.add("Carrier", "load shedding")
    n.add("Generator", "shed", bus="DE1", carrier="load shedding", p_nom=1e6)
    n.add("Carrier", "load")
    n.add("Generator", "slack", bus="DE0", carrier="load", p_nom=1e6)
    spec = draw(write(n, tmp_path), metric="installed_capacity")
    assert pies(spec) == {"DE0": {"wind": 10.0}, "DE1": {"wind": 3.0}}
    assert any("load shedding" in note for note in spec["notes"])


def test_an_unbuilt_branch_is_not_drawn(tmp_path: Path) -> None:
    n = _colocated()
    n.add("Carrier", "DC")
    n.add("Link", "dc", bus0="DE0", bus1="DE1", carrier="DC", p_nom=0.0)
    spec = draw(write(n, tmp_path), metric="installed_capacity")
    assert len(strokes(spec, "gridLine")) == 1
    assert not strokes(spec, "gridLink")
    n.links.loc["dc", "p_nom"] = 5.0
    spec = draw(write(n, tmp_path), metric="installed_capacity")
    # beside the line between the same two sites the link bows out
    [link] = strokes(spec, "gridLink")
    assert len(link["coords"]) == 3


def test_projected_coordinates_are_not_placed(tmp_path: Path) -> None:
    n = _colocated()
    n.add("Bus", "export", carrier="AC", x=1.1556e7, y=150081.0)
    spec = draw(write(n, tmp_path), metric="installed_capacity")
    assert any("no longitude and latitude" in note for note in spec["notes"])
    west, north = spec["option"]["geo"][0]["boundingCoords"][0]
    assert -10 < west < 10
    assert 50 < north < 60


def test_a_link_only_network_draws_its_sites_and_links(tmp_path: Path) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "DC"])
    n.add("Bus", ["a0", "a1"], carrier="AC", x=[10.0, 11.0], y=[50.0, 51.0])
    n.add("Link", "dc1", bus0="a0", bus1="a1", carrier="DC", p_nom=20.0)
    spec = draw(write(n, tmp_path))
    assert not pies(spec)
    assert len(strokes(spec, "gridLink")) == 1
    dots = next(s for s in spec["option"]["series"] if s["name"] == "sites")
    assert len(dots["data"]) == 2
    assert any("drawn alone" in note for note in spec["notes"])


def test_the_context_comes_from_the_tile_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = write(_colocated(), tmp_path)
    monkeypatch.setattr(osm, "default_store", SyntheticTileStore)
    spec = draw(record, metric="installed_capacity")
    roles = {s.get("mapRole") for s in spec["option"]["series"]}
    assert "water" in roles
    assert spec["option"]["geo"][0]["map"] == "land"
    broken = frozenset(
        {(z, x, y) for z in range(3, 10) for x in range(600) for y in range(400)}
    )
    monkeypatch.setattr(osm, "default_store", lambda: SyntheticTileStore(broken=broken))
    assert osm.OFFLINE_NOTE in draw(record, metric="installed_capacity")["notes"]


def test_a_long_window_is_widened_to_a_readable_shape() -> None:
    window = map_window([(0.0, 30.0), (60.0, 30.5)])
    assert 0.5 <= window.aspect <= 1.21
    tall = map_window([(10.0, -50.0), (10.5, 0.0)])
    assert 0.49 <= tall.aspect <= 1.21


def test_a_floating_layout_is_deterministic_and_centres_one_site() -> None:
    names = ["a", "b", "c", "d"]
    branches = [Branch("link", "a", "b", 1.0), Branch("line", "b", "c", 1.0)]
    first = float_layout(names, branches)
    assert first == float_layout(list(reversed(names)), branches)
    assert set(first) == set(names)
    assert float_layout(["only"], []) == {"only": (0.0, 0.0)}
