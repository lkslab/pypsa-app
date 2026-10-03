"""Parity for the four capacity kinds against `n.statistics.*`, HTTP through the
render route, in the style of `tests/test_map_metrics.py`.

The reference for a metric on `bus_carrier=X` is the sum of two `n.statistics`
calls: the bus-side non-transmission carriers (`groupby=["carrier"]`,
`carrier=<non-transmission>`) and the branch-side transmission carriers
(`components=["Line", "Link", "Transformer"]`, `at_port="bus0"`,
`carrier=<transmission>`) - `abs=1e-6`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.plots import router as plots_router
from tests.helpers.networks import (
    sited_network,
    solved,
    with_weightings,
    write_record_network,
)

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from fastapi import FastAPI


@pytest.fixture
def app(app_factory) -> FastAPI:
    # `write_record_network` puts each network in its own anonymous project;
    # the default admin user `app_factory` seeds reaches any project through
    # the admin bypass, so no explicit membership setup is needed here - the
    # role matrix itself is `test_plots_api.py`'s job.
    return app_factory((plots_router, "/plots"))


@dataclass(frozen=True)
class PlotsClient:
    client: TestClient
    network_id: uuid.UUID

    def render(self, kind: str, **params: Any) -> dict[str, Any]:
        res = self.client.post(
            "/plots/render",
            json={
                "kind": kind,
                "network_id": str(self.network_id),
                "params": params,
            },
        )
        assert res.status_code == 200, res.text
        return res.json()


@dataclass(frozen=True)
class Sited:
    plots: PlotsClient
    network: pypsa.Network


@pytest.fixture
def sited(app: FastAPI, tmp_path: Path) -> Sited:
    network = sited_network()
    network_id = write_record_network(network, tmp_path)
    return Sited(PlotsClient(TestClient(app), network_id), network)


def _transmission_carriers(n: pypsa.Network, bus_carrier: str) -> list[str]:
    index = pypsa.statistics.expressions.get_transmission_carriers(n, bus_carrier)
    return sorted({c for _, c in index})


def _reference(n: pypsa.Network, bus_carrier: str, stat: str) -> dict[str, float]:
    """The reference contract's own total per carrier for one `n.statistics.*` name."""
    transmission = _transmission_carriers(n, bus_carrier)
    non_transmission = [c for c in n.carriers.index if c not in transmission]
    fn = getattr(n.statistics, stat)

    expected: dict[str, float] = {}
    bus_side = fn(
        groupby=["carrier"],
        bus_carrier=bus_carrier,
        carrier=non_transmission,
        nice_names=False,
        drop_zero=False,
        round=12,
    )
    if not bus_side.empty:
        for carrier, value in bus_side.groupby(level="carrier").sum().items():
            expected[carrier] = expected.get(carrier, 0.0) + float(value)

    if transmission:
        branch_side = fn(
            components=["Line", "Link", "Transformer"],
            groupby=["carrier"],
            at_port="bus0",
            bus_carrier=bus_carrier,
            carrier=transmission,
            nice_names=False,
            drop_zero=False,
            round=12,
        )
        if not branch_side.empty:
            for carrier, value in branch_side.groupby(level="carrier").sum().items():
                expected[carrier] = expected.get(carrier, 0.0) + float(value)

    return {k: v for k, v in expected.items() if abs(v) > 1e-9}


def _assert_parity(actual: dict[str, float], expected: dict[str, float]) -> None:
    for key in set(actual) | set(expected):
        assert actual.get(key, 0.0) == pytest.approx(
            expected.get(key, 0.0), abs=1e-6
        ), key


# --- installed_capacity, on the unsolved sited network -----------------------


@pytest.mark.parametrize("carrier", ["AC", "H2"])
def test_installed_capacity_matches_pypsa_statistics(
    sited: Sited, carrier: str
) -> None:
    body = sited.plots.render("installed_capacity", bus_carrier=carrier)

    actual = dict(body["frame"]["rows"])
    expected = _reference(sited.network, carrier, "installed_capacity")
    _assert_parity(actual, expected)


def test_installed_capacity_excludes_the_inactive_generator(sited: Sited) -> None:
    body = sited.plots.render("installed_capacity", bus_carrier="AC")
    actual = dict(body["frame"]["rows"])

    assert "solar" not in actual


def test_group_by_bus_sums_to_the_same_total_as_group_by_carrier(
    sited: Sited,
) -> None:
    by_carrier = sited.plots.render("installed_capacity", bus_carrier="AC")
    by_bus = sited.plots.render("installed_capacity", bus_carrier="AC", group_by="bus")

    total_carrier = sum(v for _, v in by_carrier["frame"]["rows"])
    total_bus = sum(v for _, v in by_bus["frame"]["rows"])
    assert total_bus == pytest.approx(total_carrier, abs=1e-6)


def test_the_options_series_data_equals_the_frame_values(sited: Sited) -> None:
    body = sited.plots.render(
        "installed_capacity", bus_carrier="AC", chart="horizontal_bar"
    )

    frame_values = [value for _, value in body["frame"]["rows"]]
    series_data = body["option"]["series"][0]["data"]
    assert series_data == pytest.approx(frame_values)
    frame_labels = [group for group, _ in body["frame"]["rows"]]
    assert body["option"]["yAxis"]["data"] == frame_labels
    assert "title" not in body["option"]


# --- A2: a transmission member whose port 0 sits off the resolved carrier ----


def _exotic_multiport_network() -> pypsa.Network:
    """`sited_network` plus `swap3`, a link whose *first* port isn't AC at all.

    `swap3` is bus0=h1 (H2), bus1=a0 (AC), bus2=a2 (AC): two of its ports sit
    on AC (`x_ports > 1` for AC, so it counts as an AC transmission member),
    but its first port (order_key 0, by connection order) is on H2, not AC -
    the exotic shape A2 guards against. pypsa's own `at_port="bus0"` +
    `bus_carrier="AC"` reference drops such a port's value to `NaN` and
    excludes the member from the AC total entirely, since bus0 is never on
    AC; the buggy code instead attributed it to `h1`, leaking a wrong-carrier
    bus into `group_by="bus"`.
    """
    n = sited_network()
    n.add("Carrier", "swap")
    n.add("Link", "swap3", bus0="h1", bus1="a0", bus2="a2", carrier="swap", p_nom=7.0)
    return n


def test_a_transmission_members_off_carrier_port0_is_dropped_like_pypsa(
    app: FastAPI, tmp_path: Path
) -> None:
    network = _exotic_multiport_network()
    network_id = write_record_network(network, tmp_path)
    plots = PlotsClient(TestClient(app), network_id)

    by_carrier = plots.render("installed_capacity", bus_carrier="AC")
    actual_by_carrier = dict(by_carrier["frame"]["rows"])
    expected = _reference(network, "AC", "installed_capacity")
    _assert_parity(actual_by_carrier, expected)
    # `swap3`'s own carrier never contributes to the AC total at all - not
    # attributed to `h1` (the buggy behavior), not to any other bus either.
    assert "swap" not in actual_by_carrier

    by_bus = plots.render("installed_capacity", bus_carrier="AC", group_by="bus")
    actual_by_bus = dict(by_bus["frame"]["rows"])
    assert "h1" not in actual_by_bus


# --- results kinds, on a solved extendable network ---------------------------


def _extendable_network() -> pypsa.Network:
    """AC (a0, a1) + H2 (h0), extendable members, mixed expansion outcomes.

    `wind1` is forced past its installed `p_nom` by a low `p_max_pu` at half
    the snapshots. `gas1` and `batt1` are non-extendable, so their optimum
    never differs from installed. `spare1` is priced far out of the market,
    so its optimum reads back as 0 despite a nonzero installed value.
    `unused1` never contributes at all. `store1` carries
    `overnight_cost`/`discount_rate`/`lifetime` instead of `capital_cost`.
    `line1` is the one extendable branch.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=4, freq="h"))
    n.add(
        "Carrier",
        [
            "AC",
            "H2",
            "AC line",
            "wind",
            "gas",
            "battery",
            "hydrogen storage",
            "electrolysis",
            "spare",
            "unused",
        ],
    )
    n.add("Bus", ["a0", "a1"], carrier="AC")
    n.add("Bus", "h0", carrier="H2")
    n.add(
        "Line",
        "line1",
        bus0="a0",
        bus1="a1",
        x=0.1,
        s_nom=5.0,
        s_nom_extendable=True,
        capital_cost=100.0,
        carrier="AC line",
    )
    n.add(
        "Generator",
        "wind1",
        bus="a0",
        carrier="wind",
        p_nom=5.0,
        p_nom_extendable=True,
        capital_cost=50.0,
        p_max_pu=pd.Series([1.0, 0.3, 1.0, 0.3], index=n.snapshots),
    )
    n.add(
        "Generator", "gas1", bus="a1", carrier="gas", p_nom=100.0, marginal_cost=100.0
    )
    n.add(
        "Generator",
        "spare1",
        bus="h0",
        carrier="spare",
        p_nom=6.0,
        p_nom_extendable=True,
        capital_cost=100_000.0,
    )
    n.add("Generator", "unused1", bus="a0", carrier="unused", p_nom=0.0)
    n.add("StorageUnit", "batt1", bus="a1", carrier="battery", p_nom=2.0)
    n.add(
        "Store",
        "store1",
        bus="h0",
        carrier="hydrogen storage",
        e_nom=3.0,
        e_nom_extendable=True,
        overnight_cost=500.0,
        discount_rate=0.05,
        lifetime=20.0,
    )
    n.add(
        "Link",
        "electro1",
        bus0="a0",
        bus1="h0",
        carrier="electrolysis",
        p_nom=3.0,
        p_nom_extendable=True,
        capital_cost=30.0,
        efficiency=0.7,
    )
    n.add(
        "Load",
        "load_a1",
        bus="a1",
        p_set=pd.Series([8.0, 3.0, 8.0, 3.0], index=n.snapshots),
    )
    n.add(
        "Load",
        "load_h0",
        bus="h0",
        p_set=pd.Series([1.0, 1.0, 1.0, 1.0], index=n.snapshots),
    )
    return n


@pytest.fixture
def solved_plots(app: FastAPI, tmp_path: Path) -> tuple[PlotsClient, pypsa.Network]:
    network = solved(_extendable_network())
    network_id = write_record_network(network, tmp_path)
    return PlotsClient(TestClient(app), network_id), network


@pytest.mark.parametrize("kind", ["optimal_capacity", "expanded_capacity", "capex"])
@pytest.mark.parametrize("carrier", ["AC", "H2"])
def test_results_kinds_match_pypsa_statistics(
    solved_plots: tuple[PlotsClient, pypsa.Network], kind: str, carrier: str
) -> None:
    plots, network = solved_plots
    body = plots.render(kind, bus_carrier=carrier)

    actual = dict(body["frame"]["rows"])
    expected = _reference(network, carrier, kind)
    _assert_parity(actual, expected)


@pytest.mark.parametrize("kind", ["optimal_capacity", "expanded_capacity", "capex"])
def test_results_kinds_group_by_bus_sums_match_group_by_carrier(
    solved_plots: tuple[PlotsClient, pypsa.Network], kind: str
) -> None:
    plots, _network = solved_plots
    by_carrier = plots.render(kind, bus_carrier="AC")
    by_bus = plots.render(kind, bus_carrier="AC", group_by="bus")

    total_carrier = sum(v for _, v in by_carrier["frame"]["rows"])
    total_bus = sum(v for _, v in by_bus["frame"]["rows"])
    assert total_bus == pytest.approx(total_carrier, abs=1e-6)


def test_capex_matches_pypsa_statistics_under_non_unit_weightings(
    app: FastAPI, tmp_path: Path
) -> None:
    network = solved(with_weightings(_extendable_network()))
    plots = PlotsClient(TestClient(app), write_record_network(network, tmp_path))

    for carrier in ("AC", "H2"):
        body = plots.render("capex", bus_carrier=carrier)
        _assert_parity(
            dict(body["frame"]["rows"]), _reference(network, carrier, "capex")
        )
