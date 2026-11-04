"""Market metrics beyond what the parity matrix pins."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np
import pytest

from recordstats.engine import compute_statistics
from recordstats.errors import StatisticsQueryError
from recordstats.query import StatisticsQuery
from tests.recordstats.fixtures import group_of
from tests.recordstats.oracle import parity_failure, pypsa_statistics

if TYPE_CHECKING:
    import pandas as pd

    from tests.recordstats.fixtures import FixtureStore


pytestmark = group_of("ac_dc_meshed")


def _compute(
    store: FixtureStore, fixture: str, metric: str, **options: Any
) -> pd.DataFrame:
    fx = store.get(fixture)
    options = {"drop_zero": False, **options}
    query = StatisticsQuery(metric=metric, networks=fx.networks, **options)
    return compute_statistics(query, fx.records).frame


def test_revenue_input_and_output_make_both(stats_fixtures: FixtureStore) -> None:
    keys = ["component", "carrier"]
    parts = {
        d: _compute(stats_fixtures, "ac_dc_meshed", "revenue", direction=d)
        for d in ("input", "output", "both")
    }
    both = parts["both"].set_index(keys)["value"]
    split = (
        parts["input"]
        .set_index(keys)["value"]
        .add(parts["output"].set_index(keys)["value"], fill_value=0.0)
    )
    assert split.to_numpy() == pytest.approx(both.reindex(split.index).to_numpy())
    assert parts["input"]["value"].lt(0).any() or parts["output"]["value"].gt(0).any()


def test_revenue_is_the_priced_dispatch_by_scenario(
    stats_fixtures: FixtureStore,
) -> None:
    """Scenario-varying prices give each scenario its own revenue, as pypsa's."""
    fixture = stats_fixtures.get("stochastic_costs")
    query = StatisticsQuery(
        metric="revenue", networks=fixture.networks, groupby=["name"]
    )
    ours = compute_statistics(query, fixture.records)
    assert parity_failure(ours, pypsa_statistics(query, fixture)) is None
    by_scenario = ours.frame.groupby(["component", "name"])["value"].nunique()
    assert (by_scenario > 1).any()


def test_market_value_forces_the_denominator_options(
    stats_fixtures: FixtureStore,
) -> None:
    """`at_port` narrows the revenue only: the operation stays the first port's."""
    keys = ["component", "carrier"]
    options: dict[str, Any] = {"groupby_time": "sum"}

    def revenue_and_value(at_port: Any) -> pd.DataFrame:
        filters = {"at_port": at_port}
        rev = _compute(
            stats_fixtures, "ac_dc_meshed", "revenue", filters=filters, **options
        )
        mv = _compute(
            stats_fixtures, "ac_dc_meshed", "market_value", filters=filters, **options
        )
        return rev.merge(mv, on=keys, suffixes=("_rev", "_mv")).set_index(keys)

    wide = revenue_and_value("all")
    narrow = revenue_and_value([0])
    both = wide.join(narrow, lsuffix="_all", rsuffix="_0").dropna()
    # (rev_all / op) * rev_0 == (rev_0 / op) * rev_all, whatever the shared op is.
    left = both["value_mv_all"] * both["value_rev_0"]
    right = both["value_mv_0"] * both["value_rev_all"]
    assert len(both) > 1
    assert left.to_numpy() == pytest.approx(right.to_numpy(), rel=1e-6, abs=1e-6)


def test_market_value_of_nothing_is_empty(stats_fixtures: FixtureStore) -> None:
    frame = _compute(
        stats_fixtures, "ac_dc_meshed", "market_value", filters={"carrier": "nope"}
    )
    assert frame.empty


def test_prices_default_to_one_value_per_bus(stats_fixtures: FixtureStore) -> None:
    fx = stats_fixtures.get("ac_dc_meshed")
    query = StatisticsQuery(metric="prices", networks=fx.networks)
    result = compute_statistics(query, fx.records)
    assert result.dimensions == ("name",)
    assert result.unit == "currency / MWh"
    assert set(result.frame["name"]) <= set(fx.members[0].network.c.buses.static.index)


def test_prices_without_time_aggregation_are_the_raw_series(
    stats_fixtures: FixtureStore,
) -> None:
    fx = stats_fixtures.get("ac_dc_meshed")
    raw = _compute(stats_fixtures, "ac_dc_meshed", "prices", groupby_time="none")
    prices = fx.members[0].network.c.buses.dynamic.marginal_price
    first = raw[raw["snapshot"] == prices.index[0]].set_index("name")["value"]
    assert first.reindex(prices.columns).to_numpy() == pytest.approx(
        prices.iloc[0].to_numpy()
    )
    assert len(raw) == prices.size


def test_prices_none_cannot_be_grouped(stats_fixtures: FixtureStore) -> None:
    with pytest.raises(StatisticsQueryError, match="groupby"):
        _compute(
            stats_fixtures,
            "ac_dc_meshed",
            "prices",
            groupby=["bus_carrier"],
            groupby_time="none",
        )


def test_load_weighting_counts_idle_and_unused_buses(
    stats_fixtures: FixtureStore,
) -> None:
    """b0 withdraws, b1 hosts an idle generator only (no price under load
    weighting), b2 hosts no asset at all (weight 1, so its time-weighted price),
    b3 hosts an inactive generator only (listed by pypsa, so no price either)."""
    load = _compute(stats_fixtures, "price_buses", "prices").set_index("name")["value"]
    time = _compute(stats_fixtures, "price_buses", "prices", weighting="time")
    time = time.set_index("name")["value"]
    assert np.isnan(load["b1"])
    assert np.isnan(load["b3"])
    assert time["b3"] == pytest.approx(4.0)
    assert time["b1"] == pytest.approx(7.5)
    assert load["b2"] == pytest.approx(time["b2"])
    # Load of 1 and 2 MW: (10 * 1 + 12 * 2) / 3.
    assert load["b0"] == pytest.approx(34.0 / 3.0)


def test_group_price_combines_buses_by_weight(stats_fixtures: FixtureStore) -> None:
    """A group's price is `sum(price * b) / sum(b)` over its buses, here with b = 1."""
    ungrouped = _compute(
        stats_fixtures, "ac_dc_meshed", "prices", weighting="time"
    ).set_index("name")["value"]
    grouped = _compute(
        stats_fixtures,
        "ac_dc_meshed",
        "prices",
        weighting="time",
        groupby=["bus_carrier"],
    ).set_index("bus_carrier")["value"]
    buses = stats_fixtures.get("ac_dc_meshed").members[0].network.c.buses.static
    for carrier, value in grouped.items():
        members = buses.index[buses["carrier"] == carrier]
        assert value == pytest.approx(np.mean(ungrouped.loc[members]))


def test_prices_per_period_keep_the_period(stats_fixtures: FixtureStore) -> None:
    frame = _compute(stats_fixtures, "multi_period", "prices", weighting="time")
    assert frame.columns.tolist() == ["period", "name", "value"]
    assert sorted(frame["period"].unique()) == [2030, 2035, 2040]
    # The fixture's prices rise with the period, so the periods differ.
    by_bus = frame.groupby("name")["value"].nunique()
    assert (by_bus == 3).all()
