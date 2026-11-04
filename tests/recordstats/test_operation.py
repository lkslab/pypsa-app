"""Energy and operation metrics beyond what the parity matrix pins."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from recordstats.engine import compute_statistics
from recordstats.errors import StatisticsQueryError
from recordstats.query import StatisticsQuery
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    from tests.recordstats.fixtures import FixtureStore


pytestmark = group_of("ac_dc_meshed")


def _frame(
    store: FixtureStore, fixture: str, metric: str, **options: Any
) -> pd.DataFrame:
    fx = store.get(fixture)
    query = StatisticsQuery(metric=metric, networks=fx.networks, **options)
    return compute_statistics(query, fx.records).frame


def test_supply_minus_withdrawal_is_the_balance(stats_fixtures: FixtureStore) -> None:
    """On the eur validator, per (component, carrier, bus carrier) and in total."""
    options: dict[str, Any] = {"groupby": ["carrier", "bus_carrier"]}
    keys = ["component", "carrier", "bus_carrier"]
    supply = _frame(stats_fixtures, "eur_validator", "supply", **options)
    withdrawal = _frame(stats_fixtures, "eur_validator", "withdrawal", **options)
    balance = _frame(stats_fixtures, "eur_validator", "energy_balance")
    net = (
        supply.set_index(keys)["value"]
        .sub(withdrawal.set_index(keys)["value"], fill_value=0.0)
        .rename("value")
    )
    expected = balance.set_index(keys)["value"]
    both = pd.concat([net, expected], axis=1, keys=["net", "balance"]).fillna(0.0)
    assert both["net"].to_numpy() == pytest.approx(
        both["balance"].to_numpy(), rel=1e-6, abs=1e-6
    )
    assert len(both) > 5


def test_supply_clips_each_asset_and_snapshot_not_the_group(
    stats_fixtures: FixtureStore,
) -> None:
    """PHS charges and discharges: its supply is every snapshot's positive part.

    Clipping the group's net over time would give `max(balance, 0)` instead.
    """
    options: dict[str, Any] = {
        "groupby": ["carrier"],
        "filters": {"components": ["StorageUnit"]},
    }
    supply = _frame(stats_fixtures, "eur_validator", "supply", **options)
    withdrawal = _frame(stats_fixtures, "eur_validator", "withdrawal", **options)
    balance = _frame(stats_fixtures, "eur_validator", "energy_balance", **options)
    by_carrier = {
        name: frame.set_index("carrier")["value"]
        for name, frame in {
            "supply": supply,
            "withdrawal": withdrawal,
            "balance": balance,
        }.items()
    }
    net = by_carrier["balance"]["PHS"]
    assert net < 0
    assert by_carrier["supply"]["PHS"] > max(net, 0.0)
    assert by_carrier["withdrawal"]["PHS"] > max(-net, 0.0)


def test_withdrawal_is_a_positive_magnitude(stats_fixtures: FixtureStore) -> None:
    frame = _frame(stats_fixtures, "ac_dc_meshed", "withdrawal")
    assert (frame["value"] > 0).all()
    loads = frame[frame["component"] == "Load"]
    assert len(loads) == 1


def test_direction_is_energy_balance_only(stats_fixtures: FixtureStore) -> None:
    store = stats_fixtures.get("ac_dc_meshed")
    with pytest.raises(StatisticsQueryError, match="direction"):
        StatisticsQuery(metric="supply", networks=store.networks, direction="supply")


def test_energy_balance_direction_matches_the_wrappers(
    stats_fixtures: FixtureStore,
) -> None:
    for direction in ("supply", "withdrawal"):
        via_direction = _frame(
            stats_fixtures,
            "ac_dc_meshed",
            "energy_balance",
            direction=direction,
            groupby=["carrier"],
        )
        wrapper = _frame(stats_fixtures, "ac_dc_meshed", direction)
        pd.testing.assert_frame_equal(via_direction, wrapper)


def test_transmission_defaults_to_the_first_port(stats_fixtures: FixtureStore) -> None:
    default = _frame(stats_fixtures, "ac_dc_meshed", "transmission")
    first = _frame(
        stats_fixtures,
        "ac_dc_meshed",
        "transmission",
        filters={"at_port": 0},
    )
    pd.testing.assert_frame_equal(default, first)
    assert set(default["component"]) <= {"Line", "Link", "Transformer", "Process"}


def test_transmission_ignores_non_branch_components(
    stats_fixtures: FixtureStore,
) -> None:
    frame = _frame(
        stats_fixtures,
        "ac_dc_meshed",
        "transmission",
        filters={"components": ["Generator"]},
    )
    assert frame.empty


def test_curtailment_counts_series_assets_only(stats_fixtures: FixtureStore) -> None:
    """Only wind has a `p_max_pu` series on ac_dc_meshed, gas has a static one."""
    frame = _frame(stats_fixtures, "ac_dc_meshed", "curtailment")
    assert set(frame["carrier"]) == {"wind"}
    assert (frame["value"] > 0).all()


def test_capacity_factor_defaults_to_the_mean(stats_fixtures: FixtureStore) -> None:
    default = _frame(stats_fixtures, "ac_dc_meshed", "capacity_factor")
    mean = _frame(
        stats_fixtures, "ac_dc_meshed", "capacity_factor", groupby_time="mean"
    )
    pd.testing.assert_frame_equal(default, mean)
    generators = default[default["component"] == "Generator"]
    assert generators["value"].between(0, 1).all()


def test_bus_carrier_regex_is_computed(stats_fixtures: FixtureStore) -> None:
    """pypsa's `bus_carrier_unit` raises on a regex, the engine matches it."""
    plain = _frame(
        stats_fixtures, "ac_dc_meshed", "energy_balance", filters={"bus_carrier": "AC"}
    )
    regex = _frame(
        stats_fixtures, "ac_dc_meshed", "energy_balance", filters={"bus_carrier": "A."}
    )
    pd.testing.assert_frame_equal(plain, regex)


@pytest.mark.parametrize(
    "bus_carrier", ["nothing-here", ["AC", "nothing-here"], "^nothing"]
)
def test_energy_balance_refuses_an_absent_bus_carrier(
    stats_fixtures: FixtureStore, bus_carrier: str | list[str]
) -> None:
    """pypsa's `bus_carrier_unit` raises for a carrier the network lacks."""
    with pytest.raises(StatisticsQueryError, match=r"filters\.bus_carrier"):
        _frame(
            stats_fixtures,
            "ac_dc_meshed",
            "energy_balance",
            filters={"bus_carrier": bus_carrier},
        )
