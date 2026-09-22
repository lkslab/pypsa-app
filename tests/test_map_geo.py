"""The map endpoint, one bus carrier's locations and branches, read off the record.

Asserted through HTTP, in the style of `tests/test_component_tables.py`. A
hand-built network is written as a record directly rather than uploaded, so a
slow import flow does not sit between the assertion and what it is about.
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pypsa
import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.networks import router as networks_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Network
from pypsa_app.backend.services import record as record_module
from tests.helpers.networks import write_record_network

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    import httpx
    from fastapi import FastAPI


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((networks_router, "/networks"))


def _sited_network() -> pypsa.Network:
    """AC buses a0..a2 with an H2 twin at each site, plus two drawing edge cases.

    `nowhere` (AC) has an invalid `x`. `far` (H2) has an out-of-range `x` and an
    empty `location`, so it folds onto itself rather than any AC site.
    """
    n = pypsa.Network()
    for i in range(3):
        n.add("Bus", f"a{i}", carrier="AC", x=float(i), y=float(i), location=f"a{i}")
        n.add("Bus", f"h{i}", carrier="H2", location=f"a{i}")
    n.add("Bus", "nowhere", carrier="AC", x=0.0, y=0.0, location="nowhere")
    n.buses.loc["nowhere", "x"] = float("nan")  # pypsa.add() rejects a NaN x outright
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
    network_id: uuid.UUID

    def get(self, **params: Any) -> httpx.Response:
        return self.client.get(f"/networks/{self.network_id}/map", params=params)

    def fetch(self, **params: Any) -> dict[str, Any]:
        res = self.get(**params)
        assert res.status_code == 200, res.text
        return res.json()


def _write(app: FastAPI, network: pypsa.Network, tmp_path: Path) -> MapClient:
    network_id = write_record_network(network, tmp_path)
    return MapClient(TestClient(app), network_id)


@pytest.fixture
def sited(app: FastAPI, tmp_path: Path) -> MapClient:
    return _write(app, _sited_network(), tmp_path)


def test_the_default_carrier_is_ac_with_both_carriers_listed(sited: MapClient) -> None:
    body = sited.fetch()

    assert body["carrier"] == "AC"
    by_name = {c["name"]: c for c in body["carriers"]}
    assert by_name["AC"]["buses"] == 4
    assert by_name["AC"]["branches"] == 3
    assert by_name["H2"]["buses"] == 4
    assert by_name["H2"]["branches"] == 1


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


def test_an_unknown_carrier_is_a_404(sited: MapClient) -> None:
    res = sited.get(carrier="Nonesuch")

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Carrier 'Nonesuch' has no buses"


def test_a_missing_record_reads_as_gone(sited: MapClient) -> None:
    with new_session() as db:
        row = db.get(Network, sited.network_id)
        shutil.rmtree(row.record_path)

    res = sited.get()

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network record not found"


def test_reading_the_map_never_builds_the_network(
    sited: MapClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The map route reads the record through the SQL door, never through a
    full `pypsa.Network` build.

    Patches the deepest build seam, `PyPSA.build` itself, rather than
    `record_module.build_network`: `networks.load.load_network` imports
    `build_network` by name, so a patch on the module attribute never reaches
    that already-bound reference. `PyPSA` is a shared singleton, so patching
    its `build` method catches every path that ends up calling it.
    """

    def _boom(record: object) -> pypsa.Network:
        msg = f"PyPSA.build should never be called, got {record}"
        raise AssertionError(msg)

    monkeypatch.setattr(record_module.PyPSA, "build", _boom)

    sited.fetch()


def test_a_network_without_a_location_column_maps_every_bus_to_itself(
    app: FastAPI, tmp_path: Path
) -> None:
    n = pypsa.Network()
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
    n.add("Bus", "b0", carrier="AC")
    n.add("Bus", "b1", carrier="AC")
    n.buses["x"] = float("nan")
    n.buses["y"] = float("nan")

    client = _write(app, n, tmp_path)
    body = client.fetch()

    assert body["locations"]["name"] == []
    assert body["edges"]["name"] == []
    assert body["dropped"] == 2


def _two_bus_line_network() -> pypsa.Network:
    n = pypsa.Network()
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
