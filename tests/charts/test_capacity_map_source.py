"""The capacity map source: a pie per bus, sized by the engine's capacity."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.services.charts.compilers.geo import BASEMAP, basemap
from pypsa_app.backend.services.charts.definition import FORMS
from pypsa_app.backend.services.charts.sources.capacity_map import _coordinates
from pypsa_app.backend.services.charts.spec import ChartRenderError
from recordstats.engine import compute_statistics
from recordstats.query import StatisticsQuery
from recordstats.views import record_sql
from recordstats.vocabulary import StatisticsFilters
from tests.charts.helpers import render_spec
from tests.helpers.networks import sited_network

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
    record = tmp_path / str(uuid.uuid4())
    write_network_record(n, record)
    return record


def pies(spec: dict[str, Any]) -> dict[str, dict[str, float]]:
    return {
        s["name"]: {d["name"]: d["value"] for d in s["data"]}
        for s in spec["option"]["series"]
    }


def test_registered_with_one_network() -> None:
    assert FORMS["capacity_map"]["capacity_map"].max_networks == 1


@pytest.mark.parametrize("metric", ["optimal_capacity", "installed_capacity"])
@pytest.mark.parametrize("fixture", ["ac_dc_meshed", "scigrid_de"])
def test_pie_sums_equal_engine_per_bus_capacity(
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
    expected = frame.groupby("bus")["value"].sum()
    spec = render(stats_fixtures, fixture, metric=metric)
    drawn = {bus: sum(p.values()) for bus, p in pies(spec).items()}
    positive = expected[expected > 0]
    located = set(sited_buses(f.records[0]))
    assert set(drawn) == set(positive.index) & located
    for bus, total in drawn.items():
        assert total == pytest.approx(positive[bus], rel=1e-9)
    assert spec["unit"]


def sited_buses(record: Path) -> dict[str, tuple[float, float]]:
    return _coordinates(record)


def test_pies_carry_no_line_capacity(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("ac_dc_meshed")
    with record_sql(f.records[0]) as sql:
        assert "Line" in sql.components
    line_carriers = set(
        compute_statistics(
            StatisticsQuery(
                metric="installed_capacity",
                networks=f.networks,
                groupby=["carrier"],
                filters=StatisticsFilters(components=["Line"]),
            ),
            f.records,
        ).frame["carrier"]
    )
    assert line_carriers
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
    assert not (slices & (line_carriers - gen_carriers))


def test_color_keys_and_basemap(stats_fixtures: FixtureStore) -> None:
    spec = render(stats_fixtures, "ac_dc_meshed")
    for series in spec["option"]["series"]:
        assert series["coordinateSystem"] == "geo"
        for item in series["data"]:
            assert item["colorKey"] == {"dimension": "carrier", "value": item["name"]}
    assert spec["option"]["geo"]["map"] == BASEMAP
    assert spec["maps"][BASEMAP] == basemap()
    assert spec["maps"][BASEMAP]["features"]


def test_carrier_param_filters_slices(stats_fixtures: FixtureStore) -> None:
    full = pies(render(stats_fixtures, "ac_dc_meshed"))
    carrier = next(iter(next(iter(full.values()))))
    only = pies(render(stats_fixtures, "ac_dc_meshed", carrier=[carrier]))
    assert only
    assert all(set(p) == {carrier} for p in only.values())


def test_buses_without_coordinates_are_noted(tmp_path: Path) -> None:
    record = sited_record(tmp_path, {"a0": (10.0, 50.0)})
    spec = render_spec(
        "capacity_map", {"metric": "installed_capacity"}, [record], ["n"]
    ).model_dump()
    drawn = pies(spec)
    assert set(drawn) == {"a0"}  # a2 holds a storage unit but sits nowhere
    assert any("without coordinates" in n for n in spec["notes"])


def test_no_coordinates_at_all_is_refused(tmp_path: Path) -> None:
    record = sited_record(tmp_path, {})
    with pytest.raises(ChartRenderError, match="coordinates"):
        render_spec("capacity_map", {"metric": "installed_capacity"}, [record], ["n"])


def test_unknown_param_is_refused(stats_fixtures: FixtureStore) -> None:
    with pytest.raises(ChartRenderError, match="metric"):
        render(stats_fixtures, "ac_dc_meshed", metric="nope")


def test_unplaced_buses_at_the_origin_are_not_drawn(
    stats_fixtures: FixtureStore,
) -> None:
    # storage_hvdc leaves every bus at pypsa's default 0, 0
    with pytest.raises(ChartRenderError, match="coordinates"):
        render(stats_fixtures, "storage_hvdc")


def test_stores_are_not_sliced_and_are_noted(tmp_path: Path) -> None:
    record = sited_record(
        tmp_path, {"a0": (10.0, 50.0), "a2": (11.0, 51.0), "h0": (12.0, 52.0)}
    )
    spec = render_spec(
        "capacity_map", {"metric": "installed_capacity"}, [record], ["n"]
    ).model_dump()
    slices = {c for p in pies(spec).values() for c in p}
    assert "hydrogen storage" not in slices
    assert "h0" not in pies(spec)
    assert any("store" in n and "left out" in n for n in spec["notes"])


def test_link_only_network_gets_the_link_refusal(tmp_path: Path) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "DC"])
    n.add("Bus", ["a0", "a1"], carrier="AC", x=[10.0, 11.0], y=[50.0, 51.0])
    n.add("Link", "dc1", bus0="a0", bus1="a1", carrier="DC", p_nom=20.0)
    record = tmp_path / "links"
    write_network_record(n, record)
    with pytest.raises(
        ChartRenderError, match="only generators and storage units"
    ) as e:
        render_spec("capacity_map", {}, [record], ["n"])
    assert "unsolved" not in str(e.value)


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


def test_stores_are_counted_by_store_not_by_bus_carrier_group(
    tmp_path: Path,
) -> None:
    record = tmp_path / "stores"
    write_network_record(_store_network(stores=2, generator=True), record)
    spec = render_spec(
        "capacity_map", {"metric": "installed_capacity"}, [record], ["n"]
    ).model_dump()
    assert any(n.startswith("2 store(s) left out") for n in spec["notes"]), spec[
        "notes"
    ]


def test_store_only_network_refusal_names_the_stores(tmp_path: Path) -> None:
    record = tmp_path / "store-only"
    write_network_record(_store_network(stores=2, generator=False), record)
    with pytest.raises(ChartRenderError, match=r"2 store\(s\).*MWh") as e:
        render_spec("capacity_map", {"metric": "installed_capacity"}, [record], ["n"])
    assert "only generators and storage units" in str(e.value)
