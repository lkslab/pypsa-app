"""The map endpoint, one bus carrier's locations and branches, read off the record.

Asserted through HTTP, in the style of
`tests/backend/api/routes/test_component_tables.py`. A
hand-built network is written as a record directly rather than uploaded, so a
slow import flow does not sit between the assertion and what it is about.
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest
from datarecord.tools.pypsa import PyPSA
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.project_networks import router as networks_router
from recordstats import (
    clear_record_cache,
    open_record,
    record_cache_misses,
)
from tests.support.networks import (
    RecordedNetwork,
    example_network,
    two_period_network,
    write_record_network,
)

if TYPE_CHECKING:
    from pathlib import Path

    import httpx
    from fastapi import APIRouter, FastAPI


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((networks_router, "/projects"),)


def _sited_network() -> pypsa.Network:
    """AC buses a0..a2 with an H2 twin at each site, plus two drawing edge cases.

    `nowhere` (AC) has an out-of-range `x` (a NaN one is stored as the default
    0.0, so cannot stand for a missing coordinate). `far` (H2) has an
    out-of-range `x` and an empty `location`, so it folds onto itself rather
    than any AC site.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "H2", "DC", "H2 pipeline", "wind", "solar", "battery"])
    for i in range(3):
        n.add("Bus", f"a{i}", carrier="AC", x=float(i), y=float(i), location=f"a{i}")
        n.add("Bus", f"h{i}", carrier="H2", location=f"a{i}")
    n.add("Bus", "nowhere", carrier="AC", x=500.0, y=0.0, location="nowhere")
    n.add("Bus", "far", carrier="H2", x=500.0, y=0.0, location="")

    n.add("Line", "line-a0-a1", bus0="a0", bus1="a1", s_nom=100.0)
    n.add("Line", "line-a1-a2", bus0="a1", bus1="a2", s_nom=200.0)
    n.add("Link", "dc-a0-a2", bus0="a0", bus1="a2", carrier="DC", p_nom=50.0)
    n.add(
        "Link",
        "h2-pipeline",
        bus0="h0",
        bus1="h1",
        carrier="H2 pipeline",
        p_nom=30.0,
        length=42.0,
    )
    n.add("Link", "electrolysis", bus0="a0", bus1="h0", p_nom=10.0)

    n.add("Generator", ["wind1", "wind2"], bus="a0", carrier="wind", p_nom=[10.0, 20.0])
    n.add("Generator", "solar1", bus="a0", carrier="solar", p_nom=5.0)
    n.add("Load", "load1", bus="a1")
    n.add("StorageUnit", "storage1", bus="a2", carrier="battery", p_nom=15.0)
    return n


@dataclass(frozen=True)
class MapClient:
    client: TestClient
    network: RecordedNetwork

    def get(self, **params: Any) -> httpx.Response:
        return self.network.get(self.client, "map", **params)

    def fetch(self, **params: Any) -> dict[str, Any]:
        res = self.get(**params)
        assert res.status_code == 200, res.text
        return res.json()


def _write(app: FastAPI, network: pypsa.Network, tmp_path: Path) -> MapClient:
    return MapClient(TestClient(app), write_record_network(network, tmp_path))


@pytest.fixture
def sited(app: FastAPI, tmp_path: Path) -> MapClient:
    return _write(app, _sited_network(), tmp_path)


def test_the_default_carrier_is_ac_with_both_carriers_listed(sited: MapClient) -> None:
    body = sited.fetch()

    assert body["carrier"] == "AC"
    assert body["carriers"] == ["AC", "H2"]


def test_the_ac_view_drops_the_uncoordinated_bus(sited: MapClient) -> None:
    body = sited.fetch(carrier="AC")

    assert body["dropped"] == 1
    assert set(body["locations"]["name"]) == {"a0", "a1", "a2"}
    assert set(body["locations"]["bus"]) == {"a0", "a1", "a2"}
    assert len(body["edges"]["name"]) == 3
    assert "h2-pipeline" not in body["edges"]["name"]


def test_h2_buses_fold_onto_their_ac_sites_coordinates(sited: MapClient) -> None:
    ac = sited.fetch(carrier="AC")
    h2 = sited.fetch(carrier="H2")

    assert h2["dropped"] == 1  # "far"
    assert set(h2["locations"]["name"]) == {"a0", "a1", "a2"}
    assert set(h2["locations"]["bus"]) == {"h0", "h1", "h2"}

    ac_xy = dict(
        zip(ac["locations"]["name"], zip(ac["locations"]["x"], ac["locations"]["y"]))
    )
    h2_xy = dict(
        zip(h2["locations"]["name"], zip(h2["locations"]["x"], h2["locations"]["y"]))
    )
    assert h2_xy == ac_xy


def test_only_the_chosen_carriers_edges_appear(sited: MapClient) -> None:
    ac = sited.fetch(carrier="AC")
    h2 = sited.fetch(carrier="H2")

    assert set(ac["edges"]["name"]) == {"line-a0-a1", "line-a1-a2", "dc-a0-a2"}
    assert set(h2["edges"]["name"]) == {"h2-pipeline"}
    pipeline_idx = h2["edges"]["name"].index("h2-pipeline")
    assert h2["edges"]["length"][pipeline_idx] == 42.0


def test_the_electrolysis_link_is_a_conversion_not_an_edge_on_either_view(
    sited: MapClient,
) -> None:
    ac = sited.fetch(carrier="AC")
    h2 = sited.fetch(carrier="H2")

    assert "electrolysis" not in ac["edges"]["name"]
    assert "electrolysis" not in h2["edges"]["name"]

    for body in (ac, h2):
        conversions = body["conversions"]["a0"]
        names = [c["name"] for c in conversions]
        assert "electrolysis" in names
        conv = next(c for c in conversions if c["name"] == "electrolysis")
        assert conv["from_carrier"] == "AC"
        assert conv["to_carrier"] == "H2"


def test_units_are_grouped_by_location_component_and_carrier(sited: MapClient) -> None:
    body = sited.fetch(carrier="AC")

    a0_units = {(u["component"], u["carrier"]): u for u in body["units"]["a0"]}
    wind = a0_units[("Generator", "wind")]
    assert wind["count"] == 2
    assert wind["capacity"] == 30.0
    assert ("Generator", "solar") in a0_units

    a1_units = {(u["component"], u["carrier"]): u for u in body["units"]["a1"]}
    load = a1_units[("Load", "")]
    assert load["count"] == 1
    assert load["capacity"] is None


def test_edges_and_conversions_carry_no_capacity(sited: MapClient) -> None:
    body = sited.fetch(carrier="AC")

    assert "capacity" not in body["edges"]
    assert body["conversions"]["a0"]
    assert all("capacity" not in c for c in body["conversions"]["a0"])


def test_units_equal_the_engine(sited: MapClient) -> None:
    body = sited.fetch(carrier="AC")

    units = {
        (loc, u["component"], u["carrier"]): (u["count"], u["capacity"])
        for loc, items in body["units"].items()
        for u in items
    }
    assert units == {
        ("a0", "Generator", "wind"): (2, 30.0),
        ("a0", "Generator", "solar"): (1, 5.0),
        ("a1", "Load", ""): (1, None),
        ("a2", "StorageUnit", "battery"): (1, 15.0),
    }
    assert not any(c == "Link" for _, c, _ in units)


def test_an_inactive_generator_counts_and_adds_no_capacity(
    app: FastAPI, tmp_path: Path
) -> None:
    n = _sited_network()
    n.add("Generator", "off", bus="a0", carrier="wind", p_nom=100.0, active=False)

    body = _write(app, n, tmp_path).fetch(carrier="AC")

    wind = next(u for u in body["units"]["a0"] if u["carrier"] == "wind")
    assert wind["count"] == 3
    assert wind["capacity"] == 30.0


def test_a_group_counts_and_sizes_over_the_same_buses(
    app: FastAPI, tmp_path: Path
) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "wind"])
    n.add("Bus", "p", carrier="AC", x=0.0, y=0.0, location="p")
    n.add("Bus", "q", carrier="AC", x=500.0, y=0.0, location="p")
    n.add("Generator", "wind-p", bus="p", carrier="wind", p_nom=10.0)
    n.add("Generator", "wind-q", bus="q", carrier="wind", p_nom=20.0)

    body = _write(app, n, tmp_path).fetch(carrier="AC")

    (wind,) = body["units"]["p"]
    assert (wind["count"], wind["capacity"]) == (1, 10.0)


def test_a_location_naming_an_out_of_range_bus_leaves_the_referrer_in_place(
    app: FastAPI, tmp_path: Path
) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "H2"])
    n.add("Bus", "bad", carrier="AC", x=500.0, y=0.0, location="bad")
    n.add("Bus", "h", carrier="H2", x=3.0, y=4.0, location="bad")

    body = _write(app, n, tmp_path).fetch(carrier="H2")

    assert body["dropped"] == 0
    assert body["locations"]["name"] == ["bad"]
    assert body["locations"]["bus"] == ["h"]
    assert (body["locations"]["x"], body["locations"]["y"]) == ([3.0], [4.0])


def test_an_unknown_carrier_is_a_404(sited: MapClient) -> None:
    res = sited.get(carrier="Nonesuch")

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Carrier 'Nonesuch' has no buses"


def test_a_missing_record_reads_as_gone(sited: MapClient) -> None:
    shutil.rmtree(sited.network.record_dir)

    res = sited.get()

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network not found"


def test_a_map_request_opens_the_record_once_and_the_next_hits_the_cache(
    sited: MapClient,
) -> None:
    clear_record_cache()
    before = record_cache_misses()

    sited.fetch()
    assert record_cache_misses() - before == 1

    sited.fetch()
    assert record_cache_misses() - before == 1


def test_reading_the_map_never_builds_the_network(
    sited: MapClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The map route reads the record through the SQL door, never a full `pypsa.Network`
    build.

    Patches `PyPSA.build` on the tool's class, since `load_network` is imported by
    name and a module patch misses it.
    """

    def _boom(self: object, record: object) -> pypsa.Network:
        msg = f"PyPSA.build should never be called, got {record}"
        raise AssertionError(msg)

    monkeypatch.setattr(type(PyPSA), "build", _boom)

    sited.fetch()


def test_a_network_without_a_location_column_maps_every_bus_to_itself(
    app: FastAPI, tmp_path: Path
) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", "AC")
    n.add("Bus", "b0", carrier="AC", x=1.0, y=2.0)
    n.add("Bus", "b1", carrier="AC", x=3.0, y=4.0)
    n.add("Line", "l0", bus0="b0", bus1="b1", s_nom=100.0)

    client = _write(app, n, tmp_path)
    body = client.fetch()

    assert sorted(body["locations"]["name"]) == ["b0", "b1"]
    assert body["locations"]["name"] == body["locations"]["bus"]


def test_a_network_whose_buses_all_lack_coordinates_is_empty_but_not_dropped_silently(
    app: FastAPI, tmp_path: Path
) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", "AC")
    n.add("Bus", "b0", carrier="AC", x=500.0, y=500.0)
    n.add("Bus", "b1", carrier="AC", x=500.0, y=500.0)

    client = _write(app, n, tmp_path)
    body = client.fetch()

    assert body["locations"]["name"] == []
    assert body["edges"]["name"] == []
    assert body["dropped"] == 2


def _two_bus_line_network() -> pypsa.Network:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", "AC")
    n.add("Bus", "b0", carrier="AC", x=0.0, y=0.0)
    n.add("Bus", "b1", carrier="AC", x=1.0, y=1.0)
    n.add("Line", "l0", bus0="b0", bus1="b1", s_nom=100.0)
    return n


def test_a_line_with_wkt_linestring_geometry_round_trips_as_vertex_pairs(
    app: FastAPI, tmp_path: Path
) -> None:
    n = _two_bus_line_network()
    n.lines.loc["l0", "geometry"] = "LINESTRING (0 0, 0.5 0.5, 1 1)"

    client = _write(app, n, tmp_path)
    body = client.fetch()

    idx = body["edges"]["name"].index("l0")
    assert body["edges"]["geometry"][idx] == [[0.0, 0.0], [0.5, 0.5], [1.0, 1.0]]


def test_invalid_wkt_geometry_gives_null(app: FastAPI, tmp_path: Path) -> None:
    n = _two_bus_line_network()
    n.lines.loc["l0", "geometry"] = "not a geometry"

    client = _write(app, n, tmp_path)
    body = client.fetch()

    idx = body["edges"]["name"].index("l0")
    assert body["edges"]["geometry"][idx] is None


def test_a_record_without_the_geometry_column_gives_all_null(
    app: FastAPI, tmp_path: Path
) -> None:
    n = _two_bus_line_network()

    client = _write(app, n, tmp_path)
    body = client.fetch()

    assert body["edges"]["geometry"] == [None]


def test_an_empty_string_geometry_gives_null_without_logging_a_failure(
    app: FastAPI, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A netCDF round-trip turns a missing geometry into `""`, not null.

    That is the common shape for a partially-drawn network, not a parse
    failure, so it must resolve to `None` without ever reaching the
    except/warning path.
    """
    n = _two_bus_line_network()
    n.lines.loc["l0", "geometry"] = ""

    client = _write(app, n, tmp_path)
    with caplog.at_level("WARNING"):
        body = client.fetch()

    idx = body["edges"]["name"].index("l0")
    assert body["edges"]["geometry"][idx] is None
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_3d_wkt_geometry_drops_the_z_ordinate(app: FastAPI, tmp_path: Path) -> None:
    n = _two_bus_line_network()
    n.lines.loc["l0", "geometry"] = "LINESTRING Z (0 0 5, 1 1 6)"

    client = _write(app, n, tmp_path)
    body = client.fetch()

    idx = body["edges"]["name"].index("l0")
    assert body["edges"]["geometry"][idx] == [[0.0, 0.0], [1.0, 1.0]]


def test_a_mergeable_multilinestring_gives_coordinates(
    app: FastAPI, tmp_path: Path
) -> None:
    n = _two_bus_line_network()
    n.lines.loc["l0", "geometry"] = "MULTILINESTRING ((0 0, 0.5 0.5), (0.5 0.5, 1 1))"

    client = _write(app, n, tmp_path)
    body = client.fetch()

    idx = body["edges"]["name"].index("l0")
    assert body["edges"]["geometry"][idx] == [[0.0, 0.0], [0.5, 0.5], [1.0, 1.0]]


def test_an_unmergeable_multilinestring_gives_null(
    app: FastAPI, tmp_path: Path
) -> None:
    n = _two_bus_line_network()
    n.lines.loc["l0", "geometry"] = "MULTILINESTRING ((0 0, 0.5 0.5), (5 5, 6 6))"

    client = _write(app, n, tmp_path)
    body = client.fetch()

    idx = body["edges"]["name"].index("l0")
    assert body["edges"]["geometry"][idx] is None


# --- multi-period and stochastic records are refused -----------------------

_REFUSAL = (
    "the record has several investment periods or scenarios; "
    "this read serves a single-period deterministic record"
)


@pytest.fixture(params=["multi-period", "stochastic"])
def unsupported(request: pytest.FixtureRequest, app: FastAPI, tmp_path: Path):
    network = (
        two_period_network()
        if request.param == "multi-period"
        else example_network("stochastic_network")
    )
    record = write_record_network(network, tmp_path)
    return request.param, TestClient(app), record


@pytest.mark.parametrize(
    ("path", "params"),
    [
        ("map", {}),
        ("map/snapshots", {}),
        ("map/sources", {}),
        ("map/values", {"target": "bus", "source": "s:installed_capacity"}),
    ],
)
def test_map_routes_refuse_a_record_with_a_second_axis(
    unsupported, path: str, params: dict[str, str]
) -> None:
    _shape, client, record = unsupported

    res = record.get(client, path, **params)

    assert res.status_code == 422, res.text
    assert res.json()["detail"] == _REFUSAL


def test_a_record_with_a_second_axis_still_serves_tables_and_sql(
    unsupported,
) -> None:
    _shape, client, record = unsupported

    assert record.get(client, "components/Bus").status_code == 200
    with open_record(record.record_dir) as reader:
        count = reader.query(f"SELECT count(*) AS n FROM {reader.static_view('Bus')}")
    assert int(count["n"].iloc[0]) > 0
