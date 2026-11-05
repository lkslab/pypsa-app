"""The capacity map source: a pie per bus, sized by the engine's capacity."""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.charts.sources.capacity_map import BASEMAP
from pypsa_app.backend.services.map.catalog import BRANCH_COMPONENTS, statistic_query
from pypsa_app.backend.services.map.geo import network_map
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import FlatRecordRequired, open_record
from tests.backend.services.charts.helpers import render_payload
from tests.recordstats.fixtures import group_of
from tests.support.networks import sited_network

if TYPE_CHECKING:
    from pathlib import Path

    from tests.recordstats.fixtures import FixtureStore


pytestmark = group_of("ac_dc_meshed")


def render(store: FixtureStore, fixture: str, **params: Any) -> dict[str, Any]:
    f = store.get(fixture)
    return render_payload("capacity_map", params, f.records, f.networks).model_dump()


def sited_record(tmp_path: Path, coordinates: dict[str, tuple[float, float]]) -> Path:
    n = sited_network()
    for bus, (x, y) in coordinates.items():
        n.buses.loc[bus, ["x", "y"]] = (x, y)
    record = tmp_path / str(uuid.uuid4())
    write_network_record(n, record)
    return record


def pies(spec: dict[str, Any]) -> dict[str, dict[str, float]]:
    return {
        p["bus"]: {s["carrier"]: s["value"] for s in p["slices"]}
        for p in spec["data"]["pies"]
    }


def engine_capacity(record: Path, metric: str, bus_carrier: str) -> pd.DataFrame:
    """The map's per-(bus, carrier) rows, branch components dropped."""
    with open_record(record) as reader:
        query = statistic_query(
            metric, "bus", bus_carrier, is_datetime=reader.snapshot_is_timestamp
        )
        frame = reader.statistics(query).frame
    return frame[~frame["component"].isin(BRANCH_COMPONENTS)]


def map_places(record: Path) -> dict[str, tuple[float, float]]:
    locations = network_map(record, None).locations
    return {
        bus: (x, y)
        for bus, x, y in zip(locations.bus, locations.x, locations.y, strict=True)
    }


def pie_places(spec: dict[str, Any]) -> dict[str, tuple[float, float]]:
    return {p["bus"]: (p["lon"], p["lat"]) for p in spec["data"]["pies"]}


@pytest.mark.parametrize("metric", ["optimal_capacity", "installed_capacity"])
@pytest.mark.parametrize("fixture", ["ac_dc_meshed", "scigrid_de"])
def test_pie_sums_equal_engine_per_bus_capacity(
    stats_fixtures: FixtureStore, fixture: str, metric: str
) -> None:
    f = stats_fixtures.get(fixture)
    frame = engine_capacity(f.records[0], metric, "AC")
    expected = frame[frame["value"] > 0].groupby("bus")["value"].sum()
    spec = render(stats_fixtures, fixture, metric=metric)
    drawn = {bus: sum(p.values()) for bus, p in pies(spec).items()}
    placed = set(map_places(f.records[0]))
    assert set(drawn) == set(expected.index) & placed
    for bus, total in drawn.items():
        assert total == pytest.approx(expected[bus], rel=1e-9)
    assert spec["unit"]


@pytest.mark.parametrize("fixture", ["ac_dc_meshed", "scigrid_de", "storage_hvdc"])
def test_chart_and_map_place_buses_identically(
    stats_fixtures: FixtureStore, fixture: str
) -> None:
    f = stats_fixtures.get(fixture)
    spec = render(stats_fixtures, fixture, metric="installed_capacity")
    places = map_places(f.records[0])
    drawn = pie_places(spec)
    assert drawn
    for bus, place in drawn.items():
        assert place == places[bus]


def test_the_origin_is_a_place_and_is_drawn(stats_fixtures: FixtureStore) -> None:
    spec = render(stats_fixtures, "storage_hvdc", metric="installed_capacity")
    assert pies(spec)
    assert all(place == (0.0, 0.0) for place in pie_places(spec).values())


def test_an_h2_twin_is_drawn_at_its_ac_site(tmp_path: Path) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "H2", "electrolyser"])
    n.add("Bus", "a0", carrier="AC", x=10.0, y=50.0, location="a0")
    n.add("Bus", "h0", carrier="H2", location="a0")
    n.add("Generator", "g1", bus="h0", carrier="electrolyser", p_nom=4.0)
    record = tmp_path / "twin"
    write_network_record(n, record)
    spec = render_payload(
        "capacity_map",
        {"metric": "installed_capacity", "bus_carrier": "H2"},
        [record],
        ["n"],
    ).model_dump()
    assert pies(spec) == {"h0": {"electrolyser": 4.0}}
    assert pie_places(spec) == {"h0": (10.0, 50.0)}


def test_the_default_bus_carrier_is_ac_and_an_unknown_one_is_refused(
    tmp_path: Path,
) -> None:
    record = sited_record(
        tmp_path, {"a0": (10.0, 50.0), "a1": (11.0, 51.0), "a2": (12.0, 52.0)}
    )
    spec = render_payload(
        "capacity_map", {"metric": "installed_capacity"}, [record], ["n"]
    ).model_dump()
    assert set(pies(spec)) <= {"a0", "a1", "a2"}
    with pytest.raises(UnprocessableError, match="AC") as e:
        render_payload("capacity_map", {"bus_carrier": "nope"}, [record], ["n"])
    assert "H2" in str(e.value)


def test_pies_carry_no_branch_capacity(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("ac_dc_meshed")
    spec = render(stats_fixtures, "ac_dc_meshed", metric="installed_capacity")
    frame = engine_capacity(f.records[0], "installed_capacity", "AC")
    one_port = set(frame[frame["value"] > 0]["carrier"])
    with open_record(f.records[0]) as reader:
        assert "Line" in reader.components
        full = reader.statistics(
            statistic_query(
                "installed_capacity",
                "bus",
                "AC",
                is_datetime=reader.snapshot_is_timestamp,
            )
        ).frame
    branch = full[full["component"].isin(BRANCH_COMPONENTS)]
    assert (branch["value"] > 0).any()
    slices = {c for p in pies(spec).values() for c in p}
    assert slices == one_port
    total = sum(sum(p.values()) for p in pies(spec).values())
    assert total == pytest.approx(frame[frame["value"] > 0]["value"].sum())


def test_a_store_counts_as_the_engine_reports_it(tmp_path: Path) -> None:
    record = tmp_path / "stores"
    write_network_record(_store_network(stores=2, generator=True), record)
    expected = engine_capacity(record, "installed_capacity", "AC")
    stored = expected[expected["component"] == "Store"]["value"].sum()
    assert stored == pytest.approx(7.0 + 8.0)
    spec = render_payload(
        "capacity_map", {"metric": "installed_capacity"}, [record], ["n"]
    ).model_dump()
    assert pies(spec) == {"a0": {"wind": 5.0, "hydrogen storage": stored}}
    assert not any("store" in n for n in spec["notes"])


def test_the_payload_names_the_basemap_and_embeds_no_geojson(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(stats_fixtures, "ac_dc_meshed")
    assert spec["data"]["kind"] == "geo"
    assert spec["data"]["basemap"] == BASEMAP == "europe_countries"
    places = map_places(stats_fixtures.get("ac_dc_meshed").records[0])
    for pie in spec["data"]["pies"]:
        assert (pie["lon"], pie["lat"]) == places[pie["bus"]]
        assert pie["slices"]
        assert all(s["value"] > 0 for s in pie["slices"])
        assert {s["carrier"] for s in pie["slices"]} <= set(spec["carriers"])
    text = json.dumps(spec)
    assert "FeatureCollection" not in text
    assert "coordinates" not in text
    # the cache stores the payload per definition, so it stays small
    assert len(text) < 10_000


def test_carrier_param_filters_slices(stats_fixtures: FixtureStore) -> None:
    full = pies(render(stats_fixtures, "ac_dc_meshed"))
    carrier = next(iter(next(iter(full.values()))))
    only = pies(render(stats_fixtures, "ac_dc_meshed", carrier=[carrier]))
    assert only
    assert all(set(p) == {carrier} for p in only.values())


def test_buses_without_valid_coordinates_are_noted(tmp_path: Path) -> None:
    n = sited_network()
    n.buses.loc["a0", ["x", "y"]] = (10.0, 50.0)
    n.buses.loc["a2", "x"] = 500.0  # out of range, so unplaced
    record = tmp_path / "partial"
    write_network_record(n, record)
    spec = render_payload(
        "capacity_map", {"metric": "installed_capacity"}, [record], ["n"]
    ).model_dump()
    assert set(pies(spec)) == {"a0"}
    assert "1 bus(es) without valid coordinates are not on the map" in spec["notes"]


def test_no_valid_coordinates_at_all_is_refused(tmp_path: Path) -> None:
    n = sited_network()
    n.buses["x"] = 500.0
    record = tmp_path / "unplaced"
    write_network_record(n, record)
    with pytest.raises(UnprocessableError, match="has coordinates"):
        render_payload(
            "capacity_map", {"metric": "installed_capacity"}, [record], ["n"]
        )


def test_unknown_param_is_refused(stats_fixtures: FixtureStore) -> None:
    with pytest.raises(UnprocessableError, match="metric"):
        render(stats_fixtures, "ac_dc_meshed", metric="nope")


def test_link_only_network_gets_the_no_capacity_refusal(tmp_path: Path) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "DC"])
    n.add("Bus", ["a0", "a1"], carrier="AC", x=[10.0, 11.0], y=[50.0, 51.0])
    n.add("Link", "dc1", bus0="a0", bus1="a1", carrier="DC", p_nom=20.0)
    record = tmp_path / "links"
    write_network_record(n, record)
    with pytest.raises(
        UnprocessableError, match="no capacity to draw for this bus carrier"
    ):
        render_payload(
            "capacity_map", {"metric": "installed_capacity"}, [record], ["n"]
        )


def test_an_unsolved_network_is_told_to_use_installed_capacity(
    tmp_path: Path,
) -> None:
    record = tmp_path / "unsolved"
    write_network_record(_store_network(stores=0, generator=False), record)
    with pytest.raises(UnprocessableError, match=r"unsolved.*installed_capacity"):
        render_payload("capacity_map", {}, [record], ["n"])


def _store_network(*, stores: int, generator: bool) -> pypsa.Network:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "wind", "hydrogen storage"])
    n.add("Bus", ["a0"], carrier="AC", x=10.0, y=50.0)
    if generator:
        n.add("Generator", "g1", bus="a0", carrier="wind", p_nom=5.0)
    for i in range(stores):
        n.add("Store", f"s{i}", bus="a0", carrier="hydrogen storage", e_nom=7.0 + i)
    return n


def test_one_carrier_across_components_sums_into_one_slice(tmp_path: Path) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "battery"])
    n.add("Bus", ["a0"], carrier="AC", x=10.0, y=50.0)
    n.add("StorageUnit", "su", bus="a0", carrier="battery", p_nom=4.0)
    n.add("Store", "st", bus="a0", carrier="battery", e_nom=6.0)
    record = tmp_path / "battery"
    write_network_record(n, record)
    frame = engine_capacity(record, "installed_capacity", "AC")
    battery = frame[frame["carrier"] == "battery"]
    assert set(battery["component"]) == {"StorageUnit", "Store"}
    spec = render_payload(
        "capacity_map", {"metric": "installed_capacity"}, [record], ["n"]
    ).model_dump()
    assert pies(spec)["a0"]["battery"] == pytest.approx(battery["value"].sum())


def test_several_periods_or_scenarios_are_refused(stats_fixtures: FixtureStore) -> None:
    with pytest.raises(FlatRecordRequired):
        render(stats_fixtures, "multi_period")
    with pytest.raises(FlatRecordRequired):
        render(stats_fixtures, "stochastic_network")
