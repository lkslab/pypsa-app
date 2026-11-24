"""The compare fixtures: a CO2-price sweep and a three-horizon pathway."""

from __future__ import annotations

from pathlib import Path

import pytest

from recordstats import StatisticsQuery
from tests.recordstats import sector_networks
from tests.recordstats.fixtures import FixtureStore, group_of
from tests.recordstats.sector_networks import CO2_PRICES, HORIZONS


def _emissions(store: FixtureStore, name: str) -> list[float]:
    fixture = store.get(name)
    query = StatisticsQuery(metric="emissions", networks=fixture.networks)
    frame = store.compute(query, fixture).frame
    column = "network" if "network" in frame.columns else None
    if column is None:
        return [float(frame["value"].sum())]
    totals = frame.groupby(column)["value"].sum()
    return [float(totals.get(m, 0.0)) for m in fixture.networks]


@group_of("scenarios")
def test_the_sweep_has_one_optimal_member_per_price(
    stats_fixtures: FixtureStore,
) -> None:
    fixture = stats_fixtures.get("scenarios")
    assert len(fixture.members) == len(CO2_PRICES)
    for member, price in zip(fixture.members, CO2_PRICES, strict=True):
        assert member.network.meta["co2_price"] == price
        assert member.network.objective is not None


@group_of("pathway")
def test_the_pathway_has_one_member_per_horizon(
    stats_fixtures: FixtureStore,
) -> None:
    fixture = stats_fixtures.get("pathway")
    assert len(fixture.members) == len(HORIZONS)
    for member, horizon in zip(fixture.members, HORIZONS, strict=True):
        assert member.network.meta["planning_horizons"] == horizon
        assert {s.year for s in member.network.snapshots} == {horizon}


@group_of("scenarios")
def test_the_bus_carriers_are_the_five_sectors(
    stats_fixtures: FixtureStore,
) -> None:
    network = stats_fixtures.get("scenarios").members[0].network
    assert set(network.buses["carrier"]) == {"AC", "heat", "H2", "gas", "co2"}


@group_of("scenarios")
def test_emissions_fall_as_the_price_rises(stats_fixtures: FixtureStore) -> None:
    values = _emissions(stats_fixtures, "scenarios")
    assert values[0] > 0
    assert values == sorted(values, reverse=True)
    assert values[-1] < values[0]


@group_of("scenarios")
def test_the_highest_price_member_produces_hydrogen(
    stats_fixtures: FixtureStore,
) -> None:
    network = stats_fixtures.get("scenarios").members[-1].network
    assert network.links_t.p1["electrolyser"].lt(0).any()


def test_the_module_names_no_workflow() -> None:
    text = Path(sector_networks.__file__).read_text().lower()
    for word in ("pypsa-eur", "pypsa_eur", "snakemake", "workflow"):
        assert word not in text


def test_unsolved_network_builds() -> None:
    n = sector_networks.sector_network(100, 2040)
    assert n.meta["planning_horizons"] == 2040
    assert pytest.approx(n.snapshot_weightings["objective"].sum()) == 8760
