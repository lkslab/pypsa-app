"""Cost metrics beyond parity: the objective identity and pypsa's refusals."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd
import pypsa
import pytest

from recordstats.engine import compute_statistics
from recordstats.errors import StatisticsQueryError
from recordstats.query import StatisticsQuery
from recordstats.record import connect
from recordstats.vocabulary import StatisticsFilters
from tests.recordstats.fixtures import group_of
from tests.recordstats.networks import solved, write_record_dir

if TYPE_CHECKING:
    from pathlib import Path

    import duckdb

    from tests.recordstats.fixtures import FixtureStore

pytestmark = group_of("multi_period")


# The quadratic cost is set after the solve, so the objective holds none of it.
OBJECTIVE_COST_TYPES = [
    "marginal_cost",
    "marginal_cost_storage",
    "spill_cost",
    "start_up_cost",
    "shut_down_cost",
    "stand_by_cost",
]


def test_system_cost_over_the_periods_is_the_objective(
    stats_fixtures: FixtureStore,
) -> None:
    fixture = stats_fixtures.get("multi_period")
    network = fixture.members[0].network
    query = StatisticsQuery(
        metric="system_cost",
        networks=fixture.networks,
        groupby=False,
        cost_types=OBJECTIVE_COST_TYPES,
    )
    result = compute_statistics(query, fixture.records)
    assert network.objective is not None
    expected = network.objective + (network.objective_constant or 0.0)
    assert result.frame["value"].sum() == pytest.approx(expected, rel=1e-6)
    assert result.unit == "currency"
    assert set(result.frame["period"]) == {2030, 2035, 2040}


def test_system_cost_is_the_sum_of_its_parts(stats_fixtures: FixtureStore) -> None:
    fixture = stats_fixtures.get("multi_period")

    def total(metric: str) -> float:
        query = StatisticsQuery(
            metric=metric, networks=fixture.networks, groupby=["carrier"]
        )
        return float(compute_statistics(query, fixture.records).frame["value"].sum())

    assert total("system_cost") == pytest.approx(
        total("capex") + total("fom") + total("opex"), rel=1e-9
    )


def test_expanded_capex_is_capex_minus_installed(stats_fixtures: FixtureStore) -> None:
    fixture = stats_fixtures.get("multi_period")

    def frame(metric: str) -> pd.DataFrame:
        query = StatisticsQuery(
            metric=metric, networks=fixture.networks, groupby=["name"]
        )
        return compute_statistics(query, fixture.records).frame.set_index(
            ["component", "period", "name"]
        )["value"]

    expanded = frame("expanded_capex")
    both = frame("capex").sub(frame("installed_capex"), fill_value=0)
    pd.testing.assert_series_equal(
        expanded.sort_index(), both[both.abs() > 0].sort_index(), rtol=1e-9, atol=1e-9
    )


def test_expanded_capex_is_deterministic(stats_fixtures: FixtureStore) -> None:
    """Unexpanded assets cancel to exactly 0, not to run-to-run float noise."""
    fixture = stats_fixtures.get("carbon_management")
    query = StatisticsQuery(
        metric="expanded_capex",
        networks=fixture.networks,
        groupby=["carrier"],
        drop_zero=False,
    )
    first = compute_statistics(query, fixture.records).frame
    assert (first["value"] == 0).any()
    for _ in range(10):
        again = compute_statistics(query, fixture.records).frame
        # Grouped sums may differ in their last bits, but whether a group is
        # exactly 0 (nothing expanded) must never flip.
        assert ((first["value"] == 0) == (again["value"] == 0)).all()
        pd.testing.assert_frame_equal(first, again, rtol=1e-12, atol=0)


def test_overnight_cost_without_discount_rate_names_the_component(
    stats_fixtures: FixtureStore,
) -> None:
    fixture = stats_fixtures.get("ac_dc_meshed")
    query = StatisticsQuery(metric="overnight_cost", networks=fixture.networks)
    with pytest.raises(StatisticsQueryError, match=r"Generator.*discount_rate"):
        compute_statistics(query, fixture.records)


def _uneven_periods() -> pypsa.Network:
    """Two investment periods of different length and an overnight cost."""
    n = pypsa.Network()
    stamps = [(2030, t) for t in pd.date_range("2030-01-01", periods=2, freq="h")]
    stamps += [(2035, t) for t in pd.date_range("2035-01-01", periods=3, freq="h")]
    n.set_snapshots(pd.MultiIndex.from_tuples(stamps, names=["period", "timestep"]))
    n.investment_periods = [2030, 2035]
    n.add("Carrier", ["AC", "wind"])
    n.add("Bus", "b", carrier="AC")
    n.add(
        "Generator",
        "g",
        bus="b",
        carrier="wind",
        p_nom_extendable=True,
        overnight_cost=100.0,
        discount_rate=0.05,
        lifetime=20,
        build_year=2030,
    )
    return n


@pytest.mark.parametrize("metric", ["capex", "installed_capex", "expanded_capex"])
def test_overnight_cost_with_unequal_periods_is_refused(
    metric: str, tmp_path: Path
) -> None:
    network = _uneven_periods()
    with pytest.raises(ValueError, match="different durations"):
        getattr(network.statistics, metric)()
    record = tmp_path / "record"
    write_record_dir(network, record)
    query = StatisticsQuery(metric=metric, networks=["n"])
    with pytest.raises(StatisticsQueryError, match="different durations"):
        compute_statistics(query, [record])


def test_unequal_periods_without_an_overnight_cost_are_fine(tmp_path: Path) -> None:
    network = _uneven_periods()
    network.c.generators.static["overnight_cost"] = float("nan")
    network.c.generators.static["capital_cost"] = 10.0
    network.c.generators.static["p_nom"] = 5.0
    record = tmp_path / "record"
    write_record_dir(network, record)
    query = StatisticsQuery(metric="installed_capex", networks=["n"], groupby=False)
    result = compute_statistics(query, [record])
    assert result.frame["value"].tolist() == [50.0, 50.0]


def test_zero_annuity_overnight_cost_is_infinite_and_survives_drop_zero(
    tmp_path: Path,
) -> None:
    """With r=0 and an infinite lifetime the annuity is 0, so capital/0 is inf."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2030-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "wind"])
    n.add("Bus", "b", carrier="AC")
    n.add(
        "Generator",
        "g",
        bus="b",
        carrier="wind",
        p_nom_extendable=True,
        capital_cost=10.0,
        discount_rate=0.0,
    )
    n.add("Load", "load", bus="b", p_set=[1.0, 2.0])
    record = tmp_path / "record"
    write_record_dir(solved(n), record)

    query = StatisticsQuery(metric="overnight_cost", networks=["n"], groupby=False)
    value = compute_statistics(query, [record]).frame["value"]

    assert value.tolist() == [float("inf")]


@pytest.mark.parametrize("metric", ["opex", "system_cost"])
def test_bus_carrier_costs_fit_a_small_memory_limit(
    metric: str, stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A CI runner has a few GB. The per-component pieces each join the ports,
    # and a misplanned join kept every piece's hash table on the time series.
    def small() -> duckdb.DuckDBPyConnection:
        con = connect()
        con.execute("SET memory_limit='2GB'")
        return con

    monkeypatch.setattr("recordstats.record.connect", small)
    fixture = stats_fixtures.get("carbon_management")
    query = StatisticsQuery(
        metric=metric,
        networks=fixture.networks,
        filters=StatisticsFilters(bus_carrier="AC"),
    )
    assert not compute_statistics(query, fixture.records).frame.empty
