"""Weighted time reduction and group sums, against the same arithmetic in pandas."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Literal

import numpy as np
import pytest

from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.kernel.record_views import record_sql
from pypsa_app.backend.services.statistics.aggregate import (
    group_ports,
    weight_time,
)
from pypsa_app.backend.services.statistics.assets import Computation, prepare
from pypsa_app.backend.services.statistics.query import (
    SnapshotWindow,
    StatisticsQuery,
)
from tests.helpers.networks import dispatch_network, solved, with_weightings

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    import pandas as pd
    import pypsa

WEIGHTING: Literal["generators"] = "generators"


@pytest.fixture(scope="module")
def network() -> pypsa.Network:
    return solved(with_weightings(dispatch_network()))


@pytest.fixture(scope="module")
def ctx(
    network: pypsa.Network, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Computation]:
    path: Path = tmp_path_factory.mktemp("aggregate") / "record"
    write_network_record(network, path)
    with record_sql(path) as sql:
        query = StatisticsQuery(metric="supply", networks=["n"])
        yield prepare(sql, query, ["Generator", "StorageUnit"], ("carrier",))


def per_port_dispatch(ctx: Computation) -> str:
    return (
        "SELECT p.component, p.scenario, NULL::BIGINT AS period, p.name, p.bus, "
        "p.bus_carrier, p.carrier, o.snapshot AS snapshot, o.value AS value "
        f'FROM {ctx.ports} p JOIN "{ctx.sql.output("p")}" o ON o.name = p.name'
    )


def expected(network: pypsa.Network, how: str) -> pd.Series:
    p = network.c.generators.dynamic.p
    carriers = network.c.generators.static.carrier
    w = network.snapshot_weightings[WEIGHTING]
    if how == "sum":
        series = w @ p
    elif how == "mean":
        series = (w / w.sum()) @ p
    else:
        raise AssertionError(how)
    return series.groupby(carriers).sum()


@pytest.mark.parametrize("how", ["sum", "mean"])
def test_weighted_reduction_matches_pandas(
    ctx: Computation, network: pypsa.Network, how: Literal["sum", "mean"]
) -> None:
    relation, time_col = weight_time(
        ctx, per_port_dispatch(ctx), weighting=WEIGHTING, mode=how
    )
    assert time_col is None
    ctx_generators = ctx.sql.query(
        "SELECT carrier, sum(value) AS value FROM "
        f"({relation}) WHERE component = 'Generator' GROUP BY carrier"
    ).set_index("carrier")["value"]
    want = expected(network, how)
    for carrier, value in want.items():
        assert ctx_generators.get(carrier, 0.0) == pytest.approx(value)


def test_mean_divides_by_every_snapshot_not_the_rows_present(
    ctx: Computation, network: pypsa.Network
) -> None:
    # Zero dispatch is not stored, so the rows present are a subset of the axis.
    relation, _ = weight_time(
        ctx, per_port_dispatch(ctx), weighting=WEIGHTING, mode="mean"
    )
    total = ctx.sql.query(f"SELECT sum(value) AS v FROM ({relation})")["v"].iloc[0]
    sums, _ = weight_time(ctx, per_port_dispatch(ctx), weighting=WEIGHTING, mode="sum")
    summed = ctx.sql.query(f"SELECT sum(value) AS v FROM ({sums})")["v"].iloc[0]
    weights = network.snapshot_weightings[WEIGHTING]
    assert total == pytest.approx(summed / weights.sum())


def test_none_keeps_every_snapshot_unweighted(
    ctx: Computation, network: pypsa.Network
) -> None:
    relation, time_col = weight_time(
        ctx, per_port_dispatch(ctx), weighting=WEIGHTING, mode="none"
    )
    assert time_col == "snapshot"
    frame = group_ports(ctx, relation, time_col)
    assert list(frame.columns) == ["component", "carrier", "snapshot", "value"]
    gens = frame[frame["component"] == "Generator"]
    p = network.c.generators.dynamic.p
    want = p.T.groupby(network.c.generators.static.carrier).sum().T
    for carrier in want.columns:
        got = gens[gens["carrier"] == carrier].set_index("snapshot")["value"]
        aligned = got.reindex(want.index, fill_value=0.0)
        assert np.allclose(aligned, want[carrier])


def test_step_buckets_reduce_inside_each_bucket(
    ctx: Computation, network: pypsa.Network
) -> None:
    weights = network.snapshot_weightings[WEIGHTING]
    p = network.c.generators.dynamic.p.sum(axis=1)
    relation, time_col = weight_time(
        ctx, per_port_dispatch(ctx), weighting=WEIGHTING, mode="sum", step="D"
    )
    assert time_col == "step"
    daily = ctx.sql.query(
        f"SELECT step, sum(value) AS v FROM ({relation}) "
        "WHERE component = 'Generator' GROUP BY step"
    )
    assert len(daily) == 1
    assert daily["v"].iloc[0] == pytest.approx((weights * p).sum())

    relation, _ = weight_time(
        ctx, per_port_dispatch(ctx), weighting=WEIGHTING, mode="mean", step="snapshot"
    )
    each = ctx.sql.query(
        f"SELECT step, sum(value) AS v FROM ({relation}) "
        "WHERE component = 'Generator' GROUP BY step ORDER BY step"
    )
    # A mean over a one-snapshot bucket is the value itself.
    assert np.allclose(each["v"].to_numpy(), p[each["step"]].to_numpy())


def test_window_restricts_the_axis(ctx: Computation, network: pypsa.Network) -> None:
    window = SnapshotWindow(
        start=datetime(2024, 1, 1, 0, tzinfo=None),  # noqa: DTZ001
        end=datetime(2024, 1, 1, 2, tzinfo=None),  # noqa: DTZ001
    )
    relation, _ = weight_time(
        ctx,
        per_port_dispatch(ctx),
        weighting=WEIGHTING,
        mode="sum",
        window=window,
    )
    got = ctx.sql.query(
        f"SELECT sum(value) AS v FROM ({relation}) WHERE component = 'Generator'"
    )["v"].iloc[0]
    p = network.c.generators.dynamic.p.sum(axis=1).iloc[:2]
    w = network.snapshot_weightings[WEIGHTING].iloc[:2]
    assert got == pytest.approx((w * p).sum())


def test_group_ports_sums_ports_and_drops_null_keys(ctx: Computation) -> None:
    relation = (
        "SELECT * FROM (VALUES "
        "('Generator', NULL::VARCHAR, NULL::BIGINT, 'a', 'a0', 'AC', 'x', 1.0), "
        "('Generator', NULL::VARCHAR, NULL::BIGINT, 'a', 'a0', 'AC', 'x', 2.0), "
        "('Generator', NULL::VARCHAR, NULL::BIGINT, 'b', 'a0', 'AC', NULL, 4.0), "
        "('Generator', NULL::VARCHAR, NULL::BIGINT, 'c', 'a0', 'AC', 'y', "
        "'NaN'::DOUBLE)"
        ") t(component, scenario, period, name, bus, bus_carrier, carrier, value)"
    )
    frame = group_ports(ctx, relation)
    assert frame.set_index("carrier")["value"].to_dict() == {"x": 3.0, "y": 0.0}
