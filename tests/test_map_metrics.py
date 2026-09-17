"""The map metrics endpoint: capacity statistics per bus/carrier and per branch.

Asserted through HTTP, in the style of `tests/test_map_geo.py`. A hand-built
network is written as a record directly rather than uploaded, and the in-memory
`pypsa.Network` is kept alongside it so parity assertions can call
`n.statistics.*` on the exact same data the record holds.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.networks import router as networks_router
from pypsa_app.backend.cache import get_network_cache
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Network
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
    """AC buses a0..a2, H2 buses h0/h1, one of each branch shape.

    `line1` and `tr1` are plain AC transmission. `dc1` is a transmission link
    with its own carrier. `electro1` is a conversion link (one AC port, one H2
    port). `conv3` is a three-port link transmitting AC (bus0/bus1) while also
    converting to H2 at bus2, so it counts `p_nom * efficiency2` there.
    `pipeline1` is H2-H2 transmission. Every carrier is registered and no
    member shares a name with one, which a record refuses.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add(
        "Carrier",
        [
            "AC",
            "H2",
            "AC line",
            "DC",
            "electrolysis",
            "threeport",
            "wind",
            "solar",
            "battery",
            "hydrogen storage",
            "H2 pipeline",
        ],
    )
    n.add("Bus", ["a0", "a1", "a2"], carrier="AC")
    n.add("Bus", ["h0", "h1"], carrier="H2")

    n.add("Line", "line1", bus0="a0", bus1="a1", s_nom=100.0, carrier="AC line")
    n.add("Transformer", "tr1", bus0="a1", bus1="a2", s_nom=50.0)
    n.add("Link", "dc1", bus0="a0", bus1="a2", carrier="DC", p_nom=20.0)
    n.add(
        "Link",
        "electro1",
        bus0="a0",
        bus1="h0",
        carrier="electrolysis",
        p_nom=10.0,
        efficiency=0.7,
    )
    n.add(
        "Link",
        "conv3",
        bus0="a0",
        bus1="a1",
        bus2="h0",
        carrier="threeport",
        p_nom=5.0,
        efficiency=0.5,
        efficiency2=0.3,
    )
    n.add("Link", "pipeline1", bus0="h0", bus1="h1", carrier="H2 pipeline", p_nom=12.0)
    n.add("Generator", "wind1", bus="a0", carrier="wind", p_nom=10.0)
    n.add("Generator", "solarX", bus="a1", carrier="solar", p_nom=5.0, active=False)
    n.add("StorageUnit", "batt1", bus="a2", carrier="battery", p_nom=15.0)
    n.add("Store", "store1", bus="h0", carrier="hydrogen storage", e_nom=8.0)
    n.add("Load", "load1", bus="a1")
    return n


@dataclass(frozen=True)
class MetricsClient:
    client: TestClient
    network_id: uuid.UUID

    def get(self, **params: Any) -> httpx.Response:
        path = f"/networks/{self.network_id}/map/metrics"
        return self.client.get(path, params=params)

    def fetch(self, **params: Any) -> dict[str, Any]:
        res = self.get(**params)
        assert res.status_code == 200, res.text
        return res.json()


@dataclass(frozen=True)
class Sited:
    client: MetricsClient
    network: pypsa.Network


@pytest.fixture
def sited(app: FastAPI, tmp_path: Path) -> Sited:
    network = _sited_network()
    network_id = write_record_network(network, tmp_path)
    return Sited(MetricsClient(TestClient(app), network_id), network)


def _reference(
    n: pypsa.Network, bus_carrier: str
) -> tuple[dict[tuple[str, str], float], dict[tuple[str, str], float], set[str]]:
    """The parity contract's own numbers: bus-side, branch-side, `T(X)`."""
    transmission_index = pypsa.statistics.expressions.get_transmission_carriers(
        n, bus_carrier
    )
    transmission = {c for _, c in transmission_index}
    non_transmission = [c for c in n.carriers.index if c not in transmission]
    bus_side = (
        n.statistics.installed_capacity(
            groupby=["bus", "carrier"],
            bus_carrier=bus_carrier,
            carrier=non_transmission,
            nice_names=False,
            drop_zero=False,
            round=None,
        )
        .groupby(level=["bus", "carrier"])
        .sum()
    )
    branch_side = n.statistics.installed_capacity(
        components=["Line", "Link", "Transformer"],
        groupby=False,
        at_port="bus0",
        bus_carrier=bus_carrier,
        carrier=list(transmission),
        nice_names=False,
        drop_zero=False,
        round=None,
    )
    bus_map = {key: float(value) for key, value in bus_side.items()}
    branch_map = {key: float(value) for key, value in branch_side.items()}
    return bus_map, branch_map, transmission


def _assert_bus_parity(
    body: dict[str, Any], reference: dict[tuple[str, str], float]
) -> None:
    actual = dict(
        zip(
            zip(body["buses"]["bus"], body["buses"]["carrier"], strict=True),
            body["buses"]["installed_capacity"],
            strict=True,
        )
    )
    for key in set(actual) | set(reference):
        assert actual.get(key, 0.0) == pytest.approx(reference.get(key, 0.0), abs=1e-6)


def _assert_branch_parity(
    body: dict[str, Any], reference: dict[tuple[str, str], float]
) -> None:
    actual = dict(
        zip(
            zip(body["branches"]["component"], body["branches"]["name"], strict=True),
            body["branches"]["nominal_capacity"],
            strict=True,
        )
    )
    for key in set(actual) | set(reference):
        assert actual.get(key, 0.0) == pytest.approx(reference.get(key, 0.0), abs=1e-6)


def test_the_default_carrier_is_ac(sited: Sited) -> None:
    body = sited.client.fetch()
    assert body["carrier"] == "AC"


def test_an_explicit_carrier_resolves(sited: Sited) -> None:
    body = sited.client.fetch(carrier="H2")
    assert body["carrier"] == "H2"


def test_an_unknown_carrier_is_a_404(sited: Sited) -> None:
    res = sited.client.get(carrier="Nonesuch")
    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Carrier 'Nonesuch' has no buses"


def test_a_missing_record_reads_as_gone(sited: Sited) -> None:
    with new_session() as db:
        row = db.get(Network, sited.client.network_id)
        shutil.rmtree(row.record_path)

    res = sited.client.get()

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network record not found"


def test_reading_metrics_never_builds_the_network(sited: Sited) -> None:
    cache = get_network_cache()
    cache.clear()

    sited.client.fetch()

    assert cache.stats()["size"] == 0
    assert cache.stats()["misses"] == 0


def test_an_unsolved_record_reports_no_results(sited: Sited) -> None:
    body = sited.client.fetch()

    assert body["has_results"] is False
    assert body["buses"]["optimal_capacity"] is None
    assert body["buses"]["expanded_capacity"] is None
    assert body["buses"]["capex"] is None
    assert body["branches"]["optimal_capacity"] is None
    assert body["branches"]["expanded_capacity"] is None


@pytest.mark.parametrize("carrier", ["AC", "H2"])
def test_installed_capacity_matches_pypsa_statistics(
    sited: Sited, carrier: str
) -> None:
    body = sited.client.fetch(carrier=carrier)
    bus_ref, _branch_ref, _transmission = _reference(sited.network, carrier)
    _assert_bus_parity(body, bus_ref)


@pytest.mark.parametrize("carrier", ["AC", "H2"])
def test_transmission_carriers_matches_pypsa_and_excludes_bus_rows(
    sited: Sited, carrier: str
) -> None:
    body = sited.client.fetch(carrier=carrier)
    _bus_ref, _branch_ref, transmission_ref = _reference(sited.network, carrier)

    assert set(body["transmission_carriers"]) == transmission_ref
    assert not (set(body["buses"]["carrier"]) & transmission_ref)


@pytest.mark.parametrize("carrier", ["AC", "H2"])
def test_branches_are_exactly_the_transmission_branches(
    sited: Sited, carrier: str
) -> None:
    body = sited.client.fetch(carrier=carrier)
    _bus_ref, branch_ref, _transmission = _reference(sited.network, carrier)

    components = body["branches"]["component"]
    names = body["branches"]["name"]
    actual_keys = set(zip(components, names, strict=True))
    assert actual_keys == set(branch_ref)
    _assert_branch_parity(body, branch_ref)


def _bus_rows(body: dict[str, Any], bus: str) -> dict[str, float]:
    """`{carrier: installed_capacity}` for every row of `body` on `bus`."""
    return {
        carrier: value
        for row_bus, carrier, value in zip(
            body["buses"]["bus"],
            body["buses"]["carrier"],
            body["buses"]["installed_capacity"],
            strict=True,
        )
        if row_bus == bus
    }


def test_a_conversion_link_splits_across_its_two_bus_carriers(sited: Sited) -> None:
    ac = sited.client.fetch(carrier="AC")
    h2 = sited.client.fetch(carrier="H2")

    assert _bus_rows(ac, "a0")["electrolysis"] == pytest.approx(-10.0)
    assert _bus_rows(h2, "h0")["electrolysis"] == pytest.approx(7.0)  # 10 * 0.7


def test_a_three_port_link_counts_efficiency2_at_its_second_output(
    sited: Sited,
) -> None:
    h2 = sited.client.fetch(carrier="H2")

    assert _bus_rows(h2, "h0")["threeport"] == pytest.approx(1.5)  # 5 * efficiency2 0.3


def test_a_store_contributes_its_e_nom(sited: Sited) -> None:
    h2 = sited.client.fetch(carrier="H2")

    assert _bus_rows(h2, "h0")["hydrogen storage"] == pytest.approx(8.0)


def test_a_load_contributes_nothing(sited: Sited) -> None:
    ac = sited.client.fetch(carrier="AC")

    # a1 carries only the transformer's own-carrier ("") row; `load1` sits on
    # a1 too but a `Load` has no nominal attribute, so it adds no row of its own.
    assert _bus_rows(ac, "a1") == {"": pytest.approx(-50.0)}


def test_an_inactive_generator_contributes_nothing(sited: Sited) -> None:
    ac = sited.client.fetch(carrier="AC")

    assert "solar" not in _bus_rows(ac, "a1")


def test_a_record_with_no_buses_returns_the_empty_payload(
    app: FastAPI, tmp_path: Path
) -> None:
    n = pypsa.Network()
    network_id = write_record_network(n, tmp_path)
    client = MetricsClient(TestClient(app), network_id)

    body = client.fetch()

    assert body["carrier"] is None
    assert body["has_results"] is False
    assert body["transmission_carriers"] == []
    assert body["buses"]["bus"] == []
    assert body["branches"]["name"] == []
