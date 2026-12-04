"""Engine behaviour beyond parity: frame shape, units, refusals, retirement."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from recordstats.engine import (
    METRICS,
    MetricSpec,
    compute_statistics,
)
from recordstats.errors import StatisticsQueryError
from recordstats.query import StatisticsQuery
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    import pandas as pd

    from recordstats.query import StatisticsFrame
    from tests.recordstats.fixtures import FixtureStore


pytestmark = group_of("ac_dc_meshed")


def run(
    store: FixtureStore,
    fixture: str,
    metric: str = "installed_capacity",
    **options: Any,
) -> StatisticsFrame:
    f = store.get(fixture)
    query = StatisticsQuery(metric=metric, networks=f.networks, **options)
    return compute_statistics(query, f.records)


def test_unregistered_metric_fails_naming_it(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Unregister one metric to reach the unregistered-metric refusal.
    monkeypatch.delitem(METRICS, "revenue")
    f = stats_fixtures.get("ac_dc_meshed")
    query = StatisticsQuery(metric="revenue", networks=f.networks)
    with pytest.raises(NotImplementedError, match="revenue"):
        compute_statistics(query, f.records)


def test_records_must_align_with_networks(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("comparison")
    query = StatisticsQuery(metric="installed_capacity", networks=f.networks)
    with pytest.raises(ValueError, match="aligned"):
        compute_statistics(query, f.records[:1])


def test_plain_frame_shape(stats_fixtures: FixtureStore) -> None:
    result = run(stats_fixtures, "ac_dc_meshed")
    assert result.dimensions == ("component", "carrier")
    assert list(result.frame.columns) == ["component", "carrier", "value"]
    assert result.unit == "MW"
    assert (result.frame["value"] != 0).all()


def test_groupby_false_reports_names(stats_fixtures: FixtureStore) -> None:
    result = run(stats_fixtures, "ac_dc_meshed", groupby=False)
    assert result.dimensions == ("component", "name")


def test_groupby_list_gives_one_column_per_grouper(
    stats_fixtures: FixtureStore,
) -> None:
    result = run(stats_fixtures, "ac_dc_meshed", groupby=["bus", "carrier"])
    assert result.dimensions == ("component", "bus", "carrier")


def test_period_and_scenario_columns(stats_fixtures: FixtureStore) -> None:
    assert run(stats_fixtures, "multi_period").dimensions == (
        "component",
        "period",
        "carrier",
    )
    assert run(stats_fixtures, "stochastic_network").dimensions == (
        "component",
        "scenario",
        "carrier",
    )


def test_several_networks_lead_with_network(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("comparison")
    both = run(stats_fixtures, "comparison", metric="optimal_capacity")
    assert both.dimensions == ("network", "component", "carrier")
    assert list(both.frame["network"].unique()) == f.networks
    for member in f.members:
        alone = compute_statistics(
            StatisticsQuery(metric="optimal_capacity", networks=[member.id]),
            [member.record],
        ).frame
        part = both.frame[both.frame["network"] == member.id].drop(columns="network")
        assert part.reset_index(drop=True).equals(alone.reset_index(drop=True))
    # The scaled copy needs different capacities, or the comparison proves nothing.
    totals = both.frame.groupby("network")["value"].sum()
    assert totals.iloc[0] != pytest.approx(totals.iloc[1])


def test_drop_zero_is_optional(stats_fixtures: FixtureStore) -> None:
    kept = run(stats_fixtures, "model_energy", groupby=False, drop_zero=False)
    dropped = run(stats_fixtures, "model_energy", groupby=False)
    assert (kept.frame["value"] == 0).any()
    assert len(kept.frame) > len(dropped.frame)


def test_units(stats_fixtures: FixtureStore) -> None:
    assert run(stats_fixtures, "model_energy").unit == "MW"
    result = run(stats_fixtures, "model_energy", "optimal_capacity", storage=True)
    assert result.unit == "MWh"
    assert set(result.frame["component"]) <= {"Store", "StorageUnit"}


def test_storage_overrides_the_requested_components(
    stats_fixtures: FixtureStore,
) -> None:
    result = run(
        stats_fixtures,
        "model_energy",
        "optimal_capacity",
        storage=True,
        filters={"components": ["Generator"]},
    )
    assert set(result.frame["component"]) == {"Store", "StorageUnit"}


def test_storage_unit_counts_energy_through_max_hours(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("multi_period")
    power = run(stats_fixtures, "multi_period", groupby=False)
    energy = run(stats_fixtures, "multi_period", groupby=False, storage=True)

    def pick(result: StatisticsFrame) -> pd.Series:
        rows = result.frame.query("name == 'batt_1'")
        return rows.set_index("period")["value"]

    assert f.members[0].network.c.storage_units.static.loc["batt_1", "max_hours"] == 4
    assert (pick(energy) == pytest.approx(4 * pick(power))).all()


def test_assets_report_only_the_periods_they_are_active_in(
    stats_fixtures: FixtureStore,
) -> None:
    frame = run(stats_fixtures, "multi_period", groupby=False, drop_zero=False).frame
    periods = frame.groupby("name")["period"].apply(lambda s: sorted(s))
    assert periods["ccgt_old"] == [2030]  # built 2020, lifetime 12
    assert periods["peaker"] == [2030, 2035]  # built 2030, lifetime 10
    assert periods["wind_1"] == [2030, 2035, 2040]
    assert periods["electrolyser"] == [2030, 2035]  # built 2030, lifetime 8


def test_the_comparison_networks_are_one_record_each(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("comparison")
    assert len(set(f.records)) == 2


def test_no_components_counts_nothing(stats_fixtures: FixtureStore) -> None:
    result = run(stats_fixtures, "ac_dc_meshed", filters={"components": []})
    assert result.frame.empty
    assert (
        METRICS["installed_capacity"].components(
            StatisticsQuery(
                metric="installed_capacity",
                networks=["n"],
                filters={"components": []},
            )
        )
        == ()
    )
    # The seam's default must read `[]` as none as well, for later metrics.
    base = METRICS["installed_capacity"]
    default = MetricSpec(
        name=base.name,
        default_groupby=base.default_groupby,
        compute=base.compute,
        unit=base.unit,
    ).components
    assert (
        default(
            StatisticsQuery(metric="supply", networks=["n"], filters={"components": []})
        )
        == ()
    )


@pytest.mark.parametrize("field", ["carrier", "bus_carrier"])
def test_a_regex_the_record_cannot_compile_is_refused(
    stats_fixtures: FixtureStore, field: str
) -> None:
    with pytest.raises(StatisticsQueryError, match=f"filters.{field}"):
        run(stats_fixtures, "ac_dc_meshed", filters={field: "(?=g)en"})


_NON_ADDITIVE = {"capacity_factor", "market_value", "prices"}
_NO_RESULTS = {"installed_capacity", "installed_capex"}
_SIGNED = {
    "energy_balance",
    "emissions",
    "transmission",
    "revenue",
    "market_value",
    "prices",
}


@pytest.mark.parametrize("metric", sorted(METRICS))
def test_metric_facts(metric: str) -> None:
    spec = METRICS[metric]
    assert spec.additive is (metric not in _NON_ADDITIVE)
    assert spec.requires_results is (metric not in _NO_RESULTS)
    assert spec.signed is (metric in _SIGNED)


@pytest.mark.parametrize(
    ("metric", "filters"),
    [
        ("installed_capacity", {}),
        ("energy_balance", {"bus_carrier": "AC"}),
        ("transmission", {}),
    ],
)
def test_statistics_unit_equals_the_frame_unit(
    stats_fixtures: FixtureStore, metric: str, filters: dict[str, Any]
) -> None:
    f = stats_fixtures.get("ac_dc_meshed")
    reader = stats_fixtures.reader(f.members[0])
    query = StatisticsQuery(metric=metric, networks=f.networks, filters=filters)
    assert reader.statistics_unit(query) == reader.statistics(query).unit


def test_statistics_unit_builds_no_ports(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = stats_fixtures.get("ac_dc_meshed")
    reader = stats_fixtures.reader(f.members[0])
    calls: list[object] = []
    monkeypatch.setattr(
        "recordstats.assets.prepare", lambda *a, **k: calls.append((a, k))
    )
    query = StatisticsQuery(metric="installed_capacity", networks=f.networks)
    reader.statistics_unit(query)
    assert calls == []


def test_statistics_unit_refuses_an_absent_bus_carrier(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("ac_dc_meshed")
    reader = stats_fixtures.reader(f.members[0])
    query = StatisticsQuery(
        metric="energy_balance",
        networks=f.networks,
        filters={"bus_carrier": "nope"},
    )
    with pytest.raises(StatisticsQueryError):
        reader.statistics_unit(query)
