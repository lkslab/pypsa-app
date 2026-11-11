"""The `emissions` metric: the atmosphere path, the factor path and the notes."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from recordstats import StatisticsQuery
from recordstats.query import COMPONENTS
from tests.recordstats.fixtures import FixtureStore, group_of
from tests.recordstats.oracle import parity_failure

if TYPE_CHECKING:
    from recordstats import StatisticsFrame

ATMOSPHERE_NOTE = "emissions: CO₂ balance of bus carrier 'co2'"
FACTOR_NOTE = "emissions: carrier emission factors \u00d7 generator primary energy"
NEITHER_NOTE = "emissions: no CO₂ bus and no emission factors"


def _emissions(store: FixtureStore, name: str, **options: object) -> StatisticsFrame:
    fixture = store.get(name)
    query = StatisticsQuery(metric="emissions", networks=fixture.networks, **options)
    return store.compute(query, fixture)


@group_of("carbon_management")
def test_atmosphere_path_matches_the_co2_balance_without_stores(
    stats_fixtures: FixtureStore,
) -> None:
    ours = _emissions(stats_fixtures, "carbon_management")
    fixture = stats_fixtures.get("carbon_management")
    balance = StatisticsQuery(
        metric="energy_balance",
        networks=fixture.networks,
        groupby=["carrier"],
        filters={
            "bus_carrier": "co2",
            "components": [c for c in COMPONENTS if c not in {"Store", "StorageUnit"}],
        },
    )
    expected = stats_fixtures.oracle(balance, fixture)
    assert parity_failure(ours, expected) is None
    values = ours.frame.set_index("carrier")["value"]
    assert values["DAC"] < 0
    assert (values > 0).any()
    assert ours.unit == "t_co2"
    assert ours.notes == (ATMOSPHERE_NOTE,)


@group_of("ac_dc_meshed")
def test_factor_path_is_weighted_primary_energy_times_the_factor(
    stats_fixtures: FixtureStore,
) -> None:
    ours = _emissions(stats_fixtures, "ac_dc_meshed")
    n = stats_fixtures.get("ac_dc_meshed").members[0].network
    gas = n.generators.index[n.generators["carrier"] == "gas"]
    weights = n.snapshot_weightings["generators"]
    primary = n.generators_t.p[gas].div(n.generators.loc[gas, "efficiency"])
    expected = float(primary.mul(weights, axis=0).sum().sum()) * 0.24
    assert expected > 0
    values = ours.frame.set_index("carrier")["value"]
    assert values["gas"] == pytest.approx(expected)
    assert set(values.index) <= {"gas"} | set(
        n.carriers.index[n.carriers["co2_emissions"] != 0]
    )
    assert ours.notes == (FACTOR_NOTE,)


@group_of("model_energy")
def test_neither_path_gives_an_empty_frame_with_the_note(
    stats_fixtures: FixtureStore,
) -> None:
    ours = _emissions(stats_fixtures, "model_energy")
    assert ours.frame.empty
    assert ours.notes == (NEITHER_NOTE,)


@group_of("ac_dc_meshed")
def test_the_factor_path_honours_the_time_step(stats_fixtures: FixtureStore) -> None:
    whole = _emissions(stats_fixtures, "ac_dc_meshed")
    by_step = _emissions(stats_fixtures, "ac_dc_meshed", groupby_time="none")
    assert "snapshot" in by_step.frame.columns
    total = by_step.frame.groupby("carrier")["value"].sum()
    assert total["gas"] == pytest.approx(
        whole.frame.set_index("carrier")["value"]["gas"]
    )
    assert by_step.notes == whole.notes


@group_of("dynamic_generator_efficiency")
def test_the_factor_path_uses_a_time_varying_generator_efficiency(
    stats_fixtures: FixtureStore,
) -> None:
    ours = _emissions(stats_fixtures, "dynamic_generator_efficiency")
    n = stats_fixtures.get("dynamic_generator_efficiency").members[0].network
    efficiency = n.generators_t.efficiency["gen"]
    weights = n.snapshot_weightings["generators"]
    expected = float((n.generators_t.p["gen"] * weights / efficiency).sum()) * 0.2
    assert expected > 0
    values = ours.frame.set_index("carrier")["value"]
    assert values["gas"] == pytest.approx(expected)
