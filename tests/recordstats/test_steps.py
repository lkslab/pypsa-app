"""Time steps and windows: the app's own extension, hand-computed expectations.

pypsa has no `step` or `window`, so nothing here is parity-gated. The expected
values come from pandas over the solved network's own series, except the
composite metrics, which are pinned by the identity that a bucket of a one-month
window equals the unbucketed answer over that window.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import pytest

from recordstats.engine import compute_statistics
from recordstats.errors import StatisticsQueryError
from recordstats.query import StatisticsQuery
from tests.recordstats.fixtures import group_of
from tests.recordstats.networks import solved, write_record_dir
from tests.recordstats.oracle import pypsa_statistics

if TYPE_CHECKING:
    from pathlib import Path

    from tests.recordstats.fixtures import FixtureStore

pytestmark = group_of("multi_period")


FIXTURE = "model_energy"
JUNE = {"start": datetime(2019, 6, 1), "end": datetime(2019, 7, 1)}  # noqa: DTZ001


def _run(
    store: FixtureStore, metric: str, *, name: str = FIXTURE, **options: Any
) -> pd.DataFrame:
    fixture = store.get(name)
    options = {"drop_zero": False, **options}
    query = StatisticsQuery(metric=metric, networks=fixture.networks, **options)
    return compute_statistics(query, fixture.records).frame


def _generator_dispatch(store: FixtureStore) -> tuple[pd.DataFrame, pd.Series]:
    """Per-carrier generator dispatch per snapshot, and the generators weighting."""
    n = store.get(FIXTURE).members[0].network
    p = n.c.generators.dynamic.p
    by_carrier = p.T.groupby(n.c.generators.static.carrier).sum().T
    return by_carrier, n.snapshot_weightings.generators


def test_monthly_buckets_sum_to_the_total(stats_fixtures: FixtureStore) -> None:
    keys = ["component", "carrier", "bus_carrier"]
    total = _run(stats_fixtures, "energy_balance").set_index(keys)["value"]
    monthly = _run(stats_fixtures, "energy_balance", step="M")
    assert monthly["step"].nunique() == 12
    summed = monthly.groupby(keys)["value"].sum()
    assert summed.reindex(total.index).to_numpy() == pytest.approx(
        total.to_numpy(), abs=1e-3
    )


def test_step_is_the_buckets_first_snapshot(stats_fixtures: FixtureStore) -> None:
    n = stats_fixtures.get(FIXTURE).members[0].network
    monthly = _run(stats_fixtures, "energy_balance", step="M")
    first = n.snapshots.to_series().groupby(n.snapshots.to_period("M")).min()
    assert sorted(monthly["step"].unique()) == sorted(first)


def test_weekly_mean_is_the_generators_weighted_mean(
    stats_fixtures: FixtureStore,
) -> None:
    dispatch, weights = _generator_dispatch(stats_fixtures)
    got = _run(
        stats_fixtures,
        "energy_balance",
        step="W",
        groupby_time="mean",
        groupby=["carrier"],
        filters={"components": ["Generator"]},
    )
    week = dispatch.index - pd.to_timedelta(dispatch.index.dayofweek, unit="D")
    bucket = pd.Series(dispatch.index, index=dispatch.index).groupby(week.normalize())
    first = bucket.transform("min")
    weighted = dispatch.mul(weights, axis=0).groupby(first).sum()
    want = weighted.div(weights.groupby(first).sum(), axis=0)
    assert want.shape[0] > 50
    for carrier in want.columns:
        rows = got[got["carrier"] == carrier].set_index("step")["value"]
        assert rows.reindex(want.index, fill_value=0.0).to_numpy() == pytest.approx(
            want[carrier].to_numpy()
        )


def test_snapshot_step_is_pypsas_series_times_the_weight(
    stats_fixtures: FixtureStore,
) -> None:
    fixture = stats_fixtures.get(FIXTURE)
    options: dict[str, Any] = {"groupby": ["carrier", "bus_carrier"]}
    stepped = _run(stats_fixtures, "energy_balance", step="snapshot", **options)
    raw = pypsa_statistics(
        StatisticsQuery(
            metric="energy_balance",
            networks=fixture.networks,
            groupby_time="none",
            **options,
        ),
        fixture,
    )
    weights = fixture.members[0].network.snapshot_weightings.generators
    raw["value"] *= raw["snapshot"].map(weights)
    keys = ["component", "carrier", "bus_carrier", "snapshot"]
    got = stepped.rename(columns={"step": "snapshot"}).set_index(keys)["value"]
    want = raw.set_index(keys)["value"]
    live = want[want.abs() > 1e-6]
    assert len(live) > 1000
    assert got.reindex(live.index).to_numpy() == pytest.approx(live.to_numpy())


def test_window_restricts_the_total(stats_fixtures: FixtureStore) -> None:
    dispatch, weights = _generator_dispatch(stats_fixtures)
    got = _run(
        stats_fixtures,
        "energy_balance",
        groupby=["carrier"],
        filters={"components": ["Generator"]},
        window=JUNE,
    ).set_index("carrier")["value"]
    inside = (dispatch.index >= JUNE["start"]) & (dispatch.index < JUNE["end"])
    want = dispatch[inside].mul(weights[inside], axis=0).sum()
    assert got.reindex(want.index).to_numpy() == pytest.approx(want.to_numpy())


def test_window_end_is_exclusive(stats_fixtures: FixtureStore) -> None:
    n = stats_fixtures.get(FIXTURE).members[0].network
    first = n.snapshots[0].to_pydatetime()
    got = _run(
        stats_fixtures,
        "energy_balance",
        step="snapshot",
        window={"start": first, "end": n.snapshots[2].to_pydatetime()},
    )
    assert got["step"].nunique() == 2


@pytest.mark.parametrize("metric", ["capacity_factor", "market_value", "prices"])
def test_composite_buckets_divide_per_bucket(
    stats_fixtures: FixtureStore, metric: str
) -> None:
    """A month's bucket is the unbucketed answer over a window of that month."""
    options: dict[str, Any] = {"groupby_time": "mean"}
    if metric == "prices":
        options["groupby"] = ["bus_carrier"]
    bucketed = _run(stats_fixtures, metric, step="M", **options)
    windowed = _run(stats_fixtures, metric, window=JUNE, **options)
    keys = [c for c in windowed.columns if c != "value"]
    june = bucketed[bucketed["step"] == pd.Timestamp("2019-06-01")]
    june = june.drop(columns="step").set_index(keys)["value"]
    want = windowed.set_index(keys)["value"]
    assert len(want) > 0
    assert june.reindex(want.index).to_numpy() == pytest.approx(
        want.to_numpy(), nan_ok=True
    )


def test_prices_per_bus_step(stats_fixtures: FixtureStore) -> None:
    frame = _run(stats_fixtures, "prices", step="M", groupby_time="mean")
    assert list(frame.columns) == ["name", "step", "value"]
    assert frame["step"].nunique() == 12


def test_system_cost_puts_capex_and_fom_in_the_first_bucket(
    stats_fixtures: FixtureStore,
) -> None:
    keys = ["component", "carrier"]
    cost = _run(stats_fixtures, "system_cost", step="M")
    opex = _run(stats_fixtures, "opex", step="M")
    static = (
        _run(stats_fixtures, "system_cost").set_index(keys)["value"]
        - _run(stats_fixtures, "opex").set_index(keys)["value"]
    )
    assert static.abs().max() > 0
    extra = (
        cost.set_index([*keys, "step"])["value"]
        .sub(opex.set_index([*keys, "step"])["value"], fill_value=0.0)
        .reset_index()
    )
    first = extra["step"].min()
    assert (extra[extra["step"] > first]["value"].abs() < 1e-6).all()
    early = extra[extra["step"] == first].set_index(keys)["value"]
    # A zero static cost is the difference of two equal opex sums, so it
    # carries their rounding: the same 1e-6 floor as the later buckets.
    assert early.reindex(static.index, fill_value=0.0).to_numpy() == pytest.approx(
        static.to_numpy(), abs=1e-6
    )


def _static_part(
    store: FixtureStore, *, name: str = "multi_period", **options: Any
) -> pd.Series:
    """system_cost minus opex, both under `options`: capex + fom per period."""
    keys = ["component", "carrier", "period"]

    def per_period(metric: str) -> pd.Series:
        frame = _run(store, metric, name=name, groupby=["carrier"], **options)
        return frame.groupby(keys)["value"].sum()

    return per_period("system_cost").sub(per_period("opex"), fill_value=0.0)


def _hand_static_cost(n: Any) -> pd.Series:
    """capex + fom per (component, carrier, period), from the network's own statics.

    An asset costs `nom_opt * (annual + fom_cost)` in every investment period it
    is built and not retired, times the period's objective weighting. `annual`
    is `capital_cost`, or `overnight_cost` annuitised and scaled to the share of a
    year that a period's snapshots cover.
    """
    objective = n.investment_period_weightings["objective"]
    nyears = n.snapshot_weightings.objective.groupby(level="period").sum() / 8760
    rows = []
    nominals = {
        "Generator": "p_nom",
        "Link": "p_nom",
        "Line": "s_nom",
        "Store": "e_nom",
        "StorageUnit": "p_nom",
    }
    for component, nominal in nominals.items():
        static = n.c[component].static
        rate, life = static["discount_rate"], static["lifetime"]
        annuity = np.where(rate > 0, rate / (1 - (1 + rate) ** -life), 1 / life)
        overnight = static["overnight_cost"]
        opt = static[f"{nominal}_opt"]
        for period in objective.index:
            annual = static["capital_cost"].where(
                overnight.isna(), overnight * annuity * nyears[period]
            )
            cost = opt * (annual + static["fom_cost"])
            built = (static["build_year"] <= period) & (
                period < static["build_year"] + life
            )
            rows.extend(
                (
                    component,
                    static.loc[name, "carrier"],
                    period,
                    cost[name] * objective[period],
                )
                for name in static.index[built]
            )
    frame = pd.DataFrame(rows, columns=["component", "carrier", "period", "value"])
    return frame.groupby(["component", "carrier", "period"])["value"].sum()


def _period_window(
    year: int, *, hours: tuple[int, int] | None = None
) -> dict[str, datetime]:
    if hours is None:
        return {"start": datetime(year, 1, 1), "end": datetime(year + 1, 1, 1)}  # noqa: DTZ001
    return {
        "start": datetime(year, 1, 1, hours[0]),  # noqa: DTZ001
        "end": datetime(year, 1, 1, hours[1]),  # noqa: DTZ001
    }


@pytest.mark.parametrize("step", [None, "D"])
@pytest.mark.parametrize(
    "window", [_period_window(2035), _period_window(2035, hours=(1, 2))]
)
def test_system_cost_window_keeps_the_intersected_periods_full_static_cost(
    stats_fixtures: FixtureStore, step: str | None, window: dict[str, datetime]
) -> None:
    """The window is a time filter: capex and fom are per-period statics.

    A period the window touches keeps its full capex + fom, one it misses
    drops it, and a step changes only where in the period the cost lands.
    """
    full = _static_part(stats_fixtures)
    windowed = _static_part(stats_fixtures, step=step, window=window)
    kept = full[full.index.get_level_values("period") == 2035]
    assert kept.abs().max() > 0
    assert set(windowed.index.get_level_values("period")) == {2035}
    assert windowed.reindex(kept.index).to_numpy() == pytest.approx(kept.to_numpy())


def test_system_cost_window_matches_with_and_without_a_step(
    stats_fixtures: FixtureStore,
) -> None:
    window = _period_window(2035, hours=(0, 2))
    plain = _static_part(stats_fixtures, window=window)
    stepped = _static_part(stats_fixtures, step="snapshot", window=window)
    assert plain.abs().max() > 0
    pd.testing.assert_series_equal(plain, stepped, check_exact=False)


def test_multi_period_buckets_partition_per_period(
    stats_fixtures: FixtureStore,
) -> None:
    n = stats_fixtures.get("multi_period").members[0].network
    p = n.c.generators.dynamic.p
    weights = n.snapshot_weightings.generators
    carrier = n.c.generators.static.carrier
    want = (
        p.mul(weights, axis=0).T.groupby(carrier).sum().T.groupby(level="period").sum()
    )
    got = _run(
        stats_fixtures,
        "energy_balance",
        name="multi_period",
        step="D",
        groupby=["carrier"],
        filters={"components": ["Generator"]},
    )
    firsts = {
        period: min(ts for pe, ts in n.snapshots if pe == period)
        for period in want.index
    }
    assert len(got.groupby(["period", "step"])) == len(firsts)
    for period, first in firsts.items():
        rows = got[got["period"] == period]
        assert set(rows["step"]) == {first}
        values = rows.set_index("carrier")["value"]
        assert values.reindex(want.columns, fill_value=0.0).to_numpy() == (
            pytest.approx(want.loc[period].to_numpy())
        )


def test_multi_period_static_cost_lands_in_each_periods_first_bucket(
    stats_fixtures: FixtureStore,
) -> None:
    n = stats_fixtures.get("multi_period").members[0].network
    firsts = {
        period: min(ts for pe, ts in n.snapshots if pe == period)
        for period in (2030, 2035, 2040)
    }
    keys = ["component", "carrier", "period", "step"]
    cost = _run(stats_fixtures, "system_cost", name="multi_period", step="snapshot")
    opex = _run(stats_fixtures, "opex", name="multi_period", step="snapshot")
    extra = (
        cost.groupby(keys)["value"]
        .sum()
        .sub(opex.groupby(keys)["value"].sum(), fill_value=0.0)
        .reset_index()
    )
    later = extra[extra["step"] != extra["period"].map(firsts)]
    assert (later["value"].abs() < 1e-6).all()
    static = _hand_static_cost(n)
    assert static.abs().max() > 0
    first_rows = extra[extra["step"] == extra["period"].map(firsts)]
    got = first_rows.groupby(["component", "carrier", "period"])["value"].sum()
    index = static.index.union(got.index)
    assert got.reindex(index, fill_value=0.0).to_numpy() == pytest.approx(
        static.reindex(index, fill_value=0.0).to_numpy()
    )


def test_stochastic_buckets_are_per_scenario(stats_fixtures: FixtureStore) -> None:
    n = stats_fixtures.get("stochastic_network").members[0].network
    options: dict[str, Any] = {
        "name": "stochastic_network",
        "groupby": ["carrier"],
        "filters": {"components": ["Generator"]},
    }
    daily = _run(stats_fixtures, "energy_balance", step="D", **options)
    assert set(daily["scenario"]) == {"high", "low", "med"}
    assert (daily.groupby("scenario")["step"].nunique() == 365).all()
    weights = n.snapshot_weightings.generators
    p = n.c.generators.dynamic.p
    want = []
    for scenario in daily["scenario"].unique():
        dispatch = p[scenario].mul(weights, axis=0)
        carrier = n.c.generators.static.loc[scenario, "carrier"]
        per_day = (
            dispatch.groupby(dispatch.index.normalize())
            .sum()
            .T.groupby(carrier)
            .sum()
            .T.rename_axis("day")
            .reset_index()
            .melt(id_vars="day", var_name="carrier", value_name="value")
            .assign(scenario=scenario)
            .set_index(["scenario", "carrier", "day"])["value"]
        )
        want.append(per_day)
    want_all = pd.concat(want)
    got = daily.assign(day=daily["step"].dt.normalize()).set_index(
        ["scenario", "carrier", "day"]
    )["value"]
    assert len(want_all) > 365
    assert got.reindex(want_all.index, fill_value=0.0).to_numpy() == pytest.approx(
        want_all.to_numpy()
    )


def test_window_cut_bucket_is_labelled_by_its_first_in_window_snapshot(
    stats_fixtures: FixtureStore,
) -> None:
    n = stats_fixtures.get(FIXTURE).members[0].network
    start = datetime(2019, 6, 5)  # noqa: DTZ001
    end = datetime(2019, 6, 12)  # noqa: DTZ001
    stepped = _run(
        stats_fixtures, "energy_balance", step="W", window={"start": start, "end": end}
    )
    inside = n.snapshots[(n.snapshots >= start) & (n.snapshots < end)]
    assert start.weekday() != 0
    assert stepped["step"].min() == inside.min() == pd.Timestamp(start)
    assert pd.Timestamp("2019-06-03") not in set(stepped["step"])


@pytest.fixture(scope="module")
def integer_record(tmp_path_factory: pytest.TempPathFactory) -> Path:
    import pypsa

    n = pypsa.Network()
    n.set_snapshots(pd.RangeIndex(4))
    n.add("Carrier", ["AC", "gas"])
    n.add("Bus", "b", carrier="AC")
    n.add("Generator", "g", bus="b", carrier="gas", p_nom=10.0, marginal_cost=3.0)
    n.add("Load", "l", bus="b", p_set=[1.0, 2.0, 3.0, 4.0])
    solved(n)
    dest: Path = tmp_path_factory.mktemp("integer-axis") / "record"
    write_record_dir(n, dest)
    return dest


def test_integer_axis_supports_only_the_snapshot_step(integer_record: Path) -> None:
    def run(**options: Any) -> pd.DataFrame:
        query = StatisticsQuery(
            metric="energy_balance", networks=["n"], drop_zero=False, **options
        )
        return compute_statistics(query, [integer_record]).frame

    stepped = run(step="snapshot", filters={"components": ["Generator"]})
    assert stepped["step"].tolist() == [0, 1, 2, 3]
    assert stepped["value"].tolist() == pytest.approx([1.0, 2.0, 3.0, 4.0])
    for step in ("M", "W", "D"):
        with pytest.raises(StatisticsQueryError, match="step"):
            run(step=step)
