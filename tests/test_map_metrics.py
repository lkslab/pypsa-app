"""The map metrics endpoint, capacity statistics per bus/carrier and per branch.

Asserted through HTTP, in the style of `tests/test_map_geo.py`. A hand-built
network is written as a record directly rather than uploaded, and the in-memory
`pypsa.Network` is kept alongside it so parity assertions can call
`n.statistics.*` on the exact same data the record holds.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.networks import router as networks_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.record import RecordError, write_network_record
from pypsa_app.backend.kernel.record_views import record_sql
from pypsa_app.backend.models import Network
from pypsa_app.backend.services.map.metrics import (
    bus_energy_unit,
    transmission_carriers,
)
from tests.helpers.networks import (
    sited_network,
    solved,
    with_weightings,
    write_record_network,
)

if TYPE_CHECKING:
    import uuid

    import httpx
    from fastapi import FastAPI


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((networks_router, "/networks"))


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
    network = sited_network()
    network_id = write_record_network(network, tmp_path)
    return Sited(MetricsClient(TestClient(app), network_id), network)


def _reference(
    n: pypsa.Network, bus_carrier: str
) -> tuple[dict[tuple[str, str], float], dict[tuple[str, str], float], set[str]]:
    """The parity contract's own numbers, bus-side, branch-side, and `T(X)`."""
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


def test_reading_metrics_never_builds_the_network(
    sited: Sited, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The metrics route reads the record through the SQL door, never through
    a full `pypsa.Network` build.

    Patches the deepest build seam, `pypsa.Network.from_datarecord` itself,
    rather than `build_network`: callers import `build_network` by name, so a
    patch on the module attribute never reaches that already-bound reference.
    Every path that builds a network ends up calling the classmethod.
    """

    def _boom(record: object) -> pypsa.Network:
        msg = f"Network.from_datarecord should never be called, got {record}"
        raise AssertionError(msg)

    monkeypatch.setattr(pypsa.Network, "from_datarecord", _boom)

    sited.client.fetch()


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

    # a1 carries only the transformer's own-carrier ("") row. `load1` sits on
    # a1 too, but a `Load` has no nominal attribute, so it adds no row of its own.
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


def test_a_query_failure_is_a_chained_record_error(
    app: FastAPI, tmp_path: Path
) -> None:
    network_id = write_record_network(pypsa.Network(), tmp_path)
    with new_session() as db:
        row = db.get(Network, network_id)
        record_path = Path(row.record_path)

    with (
        record_sql(record_path) as sql,
        pytest.raises(RecordError) as exc_info,
    ):
        sql.query("SELECT * FROM does_not_exist")

    assert exc_info.value.__cause__ is not None


def test_a_non_identifier_attribute_is_rejected_before_building_a_view(
    app: FastAPI, tmp_path: Path
) -> None:
    network_id = write_record_network(pypsa.Network(), tmp_path)
    with new_session() as db:
        row = db.get(Network, network_id)
        record_path = Path(row.record_path)

    with record_sql(record_path) as sql, pytest.raises(RecordError):
        sql.output("bad; DROP TABLE static_Bus; --")


# --- results columns (optimal_capacity, expanded_capacity, capex) ----------


def _extendable_network() -> pypsa.Network:
    """AC (a0, a1) + H2 (h0), extendable members, mixed expansion outcomes.

    `wind1` is forced past its installed `p_nom` by a low `p_max_pu` at half
    the snapshots. `gas1` and `batt1` are non-extendable, so their optimum
    never differs from installed. `spare1` is priced far out of the market,
    so its optimum reads back as 0 despite a nonzero installed value.
    `unused1` never contributes at all - installed, optimal, expanded and
    capex all read 0 - so its (bus, carrier) group is dropped entirely.
    `store1` carries `overnight_cost`/`discount_rate`/`lifetime` instead of
    `capital_cost`. `line1` is the one extendable branch.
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


@dataclass(frozen=True)
class SolvedPair:
    solved: MetricsClient
    unsolved: MetricsClient
    network: pypsa.Network  # the solved copy, for parity calls


@pytest.fixture
def solved_pair(app: FastAPI, tmp_path: Path) -> SolvedPair:
    base = _extendable_network()
    unsolved_id = write_record_network(base.copy(), tmp_path)
    solved_network = solved(base.copy())
    solved_id = write_record_network(solved_network, tmp_path)
    client = TestClient(app)
    return SolvedPair(
        solved=MetricsClient(client, solved_id),
        unsolved=MetricsClient(client, unsolved_id),
        network=solved_network,
    )


_MetricMap = dict[tuple[str, str], float]


def _results_reference(
    n: pypsa.Network, bus_carrier: str
) -> tuple[_MetricMap, _MetricMap, _MetricMap]:
    """The parity contract's bus-side optimal/expanded/capex numbers."""
    transmission_index = pypsa.statistics.expressions.get_transmission_carriers(
        n, bus_carrier
    )
    transmission = {c for _, c in transmission_index}
    non_transmission = [c for c in n.carriers.index if c not in transmission]

    def _grouped(stat: str) -> _MetricMap:
        series = (
            getattr(n.statistics, stat)(
                groupby=["bus", "carrier"],
                bus_carrier=bus_carrier,
                carrier=non_transmission,
                nice_names=False,
                drop_zero=False,
                # `round=None` inherits the module option (5 dp), too coarse
                # for a fractional capex value, so ask for full precision instead.
                round=12,
            )
            .groupby(level=["bus", "carrier"])
            .sum()
        )
        return {key: float(value) for key, value in series.items()}

    optimal = _grouped("optimal_capacity")
    expanded = _grouped("expanded_capacity")
    capex = _grouped("capex")
    return optimal, expanded, capex


def _branch_results_reference(
    n: pypsa.Network, bus_carrier: str
) -> tuple[_MetricMap, _MetricMap]:
    """The parity contract's branch-side optimal/expanded numbers."""
    transmission_index = pypsa.statistics.expressions.get_transmission_carriers(
        n, bus_carrier
    )
    transmission = list({c for _, c in transmission_index})

    def _branch(stat: str) -> _MetricMap:
        series = getattr(n.statistics, stat)(
            components=["Line", "Link", "Transformer"],
            groupby=False,
            at_port="bus0",
            bus_carrier=bus_carrier,
            carrier=transmission,
            nice_names=False,
            drop_zero=False,
            round=12,
        )
        return {key: float(value) for key, value in series.items()}

    return _branch("optimal_capacity"), _branch("expanded_capacity")


def _bus_metric_map(body: dict[str, Any], column: str) -> _MetricMap:
    return dict(
        zip(
            zip(body["buses"]["bus"], body["buses"]["carrier"], strict=True),
            body["buses"][column],
            strict=True,
        )
    )


def _branch_metric_map(body: dict[str, Any], column: str) -> _MetricMap:
    return dict(
        zip(
            zip(body["branches"]["component"], body["branches"]["name"], strict=True),
            body["branches"][column],
            strict=True,
        )
    )


def _assert_metric_parity(actual: _MetricMap, reference: _MetricMap) -> None:
    for key in set(actual) | set(reference):
        assert actual.get(key, 0.0) == pytest.approx(reference.get(key, 0.0), abs=1e-6)


def test_a_solved_record_reports_has_results_and_every_column_present(
    solved_pair: SolvedPair,
) -> None:
    body = solved_pair.solved.fetch()

    assert body["has_results"] is True
    assert body["buses"]["optimal_capacity"] is not None
    assert body["buses"]["expanded_capacity"] is not None
    assert body["buses"]["capex"] is not None
    assert body["branches"]["optimal_capacity"] is not None
    assert body["branches"]["expanded_capacity"] is not None


@pytest.mark.parametrize("carrier", ["AC", "H2"])
def test_bus_side_results_match_pypsa_statistics(
    solved_pair: SolvedPair, carrier: str
) -> None:
    body = solved_pair.solved.fetch(carrier=carrier)
    optimal_ref, expanded_ref, capex_ref = _results_reference(
        solved_pair.network, carrier
    )

    _assert_metric_parity(_bus_metric_map(body, "optimal_capacity"), optimal_ref)
    _assert_metric_parity(_bus_metric_map(body, "expanded_capacity"), expanded_ref)
    _assert_metric_parity(_bus_metric_map(body, "capex"), capex_ref)


def test_branch_results_match_pypsa_statistics(solved_pair: SolvedPair) -> None:
    body = solved_pair.solved.fetch(carrier="AC")
    optimal_ref, expanded_ref = _branch_results_reference(solved_pair.network, "AC")

    _assert_metric_parity(_branch_metric_map(body, "optimal_capacity"), optimal_ref)
    _assert_metric_parity(_branch_metric_map(body, "expanded_capacity"), expanded_ref)


def test_a_member_whose_optimum_is_zero_reads_as_zero_not_missing(
    solved_pair: SolvedPair,
) -> None:
    body = solved_pair.solved.fetch(carrier="H2")

    optimal = _bus_metric_map(body, "optimal_capacity")
    assert ("h0", "spare") in optimal
    assert optimal[("h0", "spare")] == pytest.approx(0.0)


def test_a_group_with_all_four_metrics_zero_is_absent(solved_pair: SolvedPair) -> None:
    body = solved_pair.solved.fetch(carrier="AC")

    assert ("a0", "unused") not in _bus_metric_map(body, "installed_capacity")


def test_expansion_is_zero_or_positive_matching_the_rule(
    solved_pair: SolvedPair,
) -> None:
    body = solved_pair.solved.fetch(carrier="AC")
    expanded = _bus_metric_map(body, "expanded_capacity")

    assert expanded[("a0", "wind")] > 0.0
    assert expanded[("a1", "gas")] == pytest.approx(0.0)


def test_bus_side_expanded_capacity_is_gated_per_component(
    app: FastAPI, tmp_path: Path
) -> None:
    """Two one-port components sharing a carrier at one bus, one expanding and
    one shrinking. pypsa gates the abs comparison per (component, bus,
    carrier) before summing the gated result across components - gating the
    combined total instead lets the shrink mask the expansion.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "x"])
    n.add("Bus", "a0", carrier="AC")
    n.add("Generator", "g", bus="a0", carrier="x", p_nom=10.0, p_nom_extendable=True)
    n.add("StorageUnit", "s", bus="a0", carrier="x", p_nom=10.0, p_nom_extendable=True)
    n.generators.loc["g", "p_nom_opt"] = 15.0
    n.storage_units.loc["s", "p_nom_opt"] = 5.0

    network_id = write_record_network(n, tmp_path)
    client = MetricsClient(TestClient(app), network_id)

    body = client.fetch(carrier="AC")

    reference = (
        n.statistics.expanded_capacity(
            groupby=["bus", "carrier"],
            bus_carrier="AC",
            nice_names=False,
            drop_zero=False,
            round=12,
        )
        .groupby(level=["bus", "carrier"])
        .sum()
    )
    expanded = _bus_metric_map(body, "expanded_capacity")
    assert expanded[("a0", "x")] == pytest.approx(
        float(reference[("a0", "x")]), abs=1e-6
    )


def test_the_overnight_cost_member_actually_took_the_overnight_branch(
    solved_pair: SolvedPair,
) -> None:
    """`store1` prices through `overnight_cost`/`discount_rate`/`lifetime`, not
    `capital_cost` (left at its default 0.0). Its capex must differ from the
    linear `e_nom_opt * capital_cost` term, or a bug that always fell back to
    the linear term would still pass the bus-side parity test for the wrong
    reason.
    """
    body = solved_pair.solved.fetch(carrier="H2")

    capex = _bus_metric_map(body, "capex")[("h0", "hydrogen storage")]
    store1 = solved_pair.network.stores.loc["store1"]
    linear_term = store1["e_nom_opt"] * store1["capital_cost"]
    assert capex != pytest.approx(linear_term)


@pytest.mark.parametrize("carrier", ["AC", "H2"])
def test_the_unsolved_twin_still_returns_null_results(
    solved_pair: SolvedPair, carrier: str
) -> None:
    body = solved_pair.unsolved.fetch(carrier=carrier)

    assert body["has_results"] is False
    assert body["buses"]["optimal_capacity"] is None
    assert body["buses"]["expanded_capacity"] is None
    assert body["buses"]["capex"] is None
    assert body["branches"]["optimal_capacity"] is None
    assert body["branches"]["expanded_capacity"] is None


def test_the_unsolved_twins_installed_capacity_is_unchanged(
    solved_pair: SolvedPair,
) -> None:
    solved_body = solved_pair.solved.fetch(carrier="AC")
    unsolved_body = solved_pair.unsolved.fetch(carrier="AC")

    solved_installed = _bus_metric_map(solved_body, "installed_capacity")
    unsolved_installed = _bus_metric_map(unsolved_body, "installed_capacity")
    # `wind1`'s installed p_nom is the same on both twins - only its optimum
    # differs after solving.
    assert unsolved_installed[("a0", "wind")] == pytest.approx(
        solved_installed[("a0", "wind")]
    )


# --- real snapshot weightings ----------------------------------------------


@pytest.fixture
def weighted_pair(app: FastAPI, tmp_path: Path) -> SolvedPair:
    """`_extendable_network` solved under non-unit objective/generators/stores."""
    network = solved(with_weightings(_extendable_network()))
    network_id = write_record_network(network, tmp_path)
    client = MetricsClient(TestClient(app), network_id)
    return SolvedPair(solved=client, unsolved=client, network=network)


@pytest.mark.parametrize("carrier", ["AC", "H2"])
def test_weighted_results_match_pypsa_statistics(
    weighted_pair: SolvedPair, carrier: str
) -> None:
    body = weighted_pair.solved.fetch(carrier=carrier)
    optimal_ref, expanded_ref, capex_ref = _results_reference(
        weighted_pair.network, carrier
    )

    _assert_metric_parity(_bus_metric_map(body, "optimal_capacity"), optimal_ref)
    _assert_metric_parity(_bus_metric_map(body, "expanded_capacity"), expanded_ref)
    _assert_metric_parity(_bus_metric_map(body, "capex"), capex_ref)


def test_capex_annuitizes_over_the_objective_weighting_not_another_column(
    weighted_pair: SolvedPair,
) -> None:
    n = weighted_pair.network
    objective_years = n.snapshot_weightings["objective"].sum() / 8760
    assert objective_years == pytest.approx(n.nyears)
    for other in ("generators", "stores"):
        assert n.snapshot_weightings[other].sum() / 8760 != pytest.approx(n.nyears)

    body = weighted_pair.solved.fetch(carrier="H2")
    capex = _bus_metric_map(body, "capex")[("h0", "hydrogen storage")]

    store = n.stores.loc["store1"]
    rate, life = store["discount_rate"], store["lifetime"]
    annuity = rate / (1 - (1 + rate) ** -life)
    expected = store["e_nom_opt"] * store["overnight_cost"] * annuity * n.nyears
    assert capex == pytest.approx(expected, abs=1e-6)


def _blank_values_network() -> pypsa.Network:
    """AC buses of units "", "MWh_el" and a second real one, a link with no carrier."""
    n = pypsa.Network()
    n.add("Carrier", ["AC", "H2", "DC"])
    n.add("Bus", "blank", carrier="AC", unit="")
    n.add("Bus", "el", carrier="AC", unit="MWh_el")
    n.add("Bus", "h0", carrier="H2", unit="MWh_H2")
    n.add("Bus", "h1", carrier="H2", unit="kg")
    n.add("Link", "named", bus0="blank", bus1="el", carrier="DC", p_nom=1.0)
    n.add("Link", "unnamed", bus0="el", bus1="blank", p_nom=1.0)
    return n


def test_bus_energy_unit_ignores_blank_units(tmp_path: Path) -> None:
    record = tmp_path / "record"
    write_network_record(_blank_values_network(), record)
    with record_sql(record) as sql:
        assert bus_energy_unit(sql, "AC") == "MWh_el"
        assert bus_energy_unit(sql, "H2") == "MWh"  # two real units: the default
        assert bus_energy_unit(sql, "H2", default="x") == "x"
        assert bus_energy_unit(sql, "absent") == "MWh"


def test_transmission_carriers_leave_out_a_blank_carrier(tmp_path: Path) -> None:
    record = tmp_path / "record"
    write_network_record(_blank_values_network(), record)
    with record_sql(record) as sql:
        assert transmission_carriers(sql, "AC") == ["DC"]
