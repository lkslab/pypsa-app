"""Time steps and windows: the app's own extension, hand-computed expectations.

pypsa has no `step` or `window`, so nothing here is parity-gated. The expected
values come from pandas over the solved network's own series, except the
composite metrics, which are pinned by the identity that a bucket of a one-month
window equals the unbucketed answer over that window.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest

from pypsa_app.backend.services.record import write_network_record
from pypsa_app.backend.services.statistics.engine import compute_statistics
from pypsa_app.backend.services.statistics.query import (
    StatisticsQuery,
    StatisticsQueryError,
)
from tests.helpers.networks import solved
from tests.statistics.oracle import pypsa_statistics

if TYPE_CHECKING:
    from pathlib import Path

    from tests.statistics.fixtures import FixtureStore

FIXTURE = "model_energy"
JUNE = {"start": datetime(2019, 6, 1), "end": datetime(2019, 7, 1)}  # noqa: DTZ001


def _run(store: FixtureStore, metric: str, **options: Any) -> pd.DataFrame:
    fixture = store.get(FIXTURE)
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
    assert early.reindex(static.index, fill_value=0.0).to_numpy() == pytest.approx(
        static.to_numpy()
    )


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
    write_network_record(n, dest)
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
