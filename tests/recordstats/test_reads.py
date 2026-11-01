"""The typed reads of `RecordReader`, each against a record built for it."""

# `AttributeValues.values` is a list of rows, not a pandas attribute.
# ruff: noqa: PD011

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import duckdb
import pandas as pd
import pypsa
import pytest
from pypsa.statistics.expressions import get_transmission_branches

from recordstats import attributes, axis
from recordstats.axis import StepAxis, horizon, steps_metadata
from recordstats.cache import open_record
from recordstats.errors import (
    AttributeNotFoundError,
    ComponentNotFoundError,
    FlatRecordRequired,
    RecordReadError,
)
from recordstats.reader import sliced
from recordstats.time import Window
from tests.recordstats.fixtures import multi_period_cost_network
from tests.recordstats.networks import (
    dispatch_network,
    solved,
    with_weightings,
    write_record_dir,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from recordstats.reader import RecordReader


def _record(n: pypsa.Network, tmp_path: Path, name: str = "record") -> Path:
    path = tmp_path / name
    write_record_dir(n, path)
    return path


@pytest.fixture
def reader_of(tmp_path: Path) -> Iterator[Any]:
    """A factory opening a network as a record, every reader closed on teardown."""
    opened: list[RecordReader] = []

    def open_network(n: pypsa.Network) -> RecordReader:
        reader = open_record(_record(n, tmp_path, f"record-{len(opened)}"))
        opened.append(reader)
        return reader

    yield open_network
    for reader in opened:
        reader.close()


def _drop_rows(path: Path, relative: str, where: str, params: list[object]) -> None:
    """Delete the rows of one record parquet file matching `where`."""
    file = path / relative
    scratch = file.with_suffix(".tmp")
    con = duckdb.connect()
    con.execute(
        f"COPY (SELECT * FROM read_parquet('{file}') WHERE NOT ({where})) "
        f"TO '{scratch}' (FORMAT PARQUET)",
        params,
    )
    con.close()
    scratch.replace(file)


def _network(snapshots: pd.Index | None = None) -> pypsa.Network:
    n = pypsa.Network()
    n.set_snapshots(
        snapshots
        if snapshots is not None
        else pd.date_range("2024-01-01", periods=6, freq="h")
    )
    return n


# --- static, connections, members, carriers, metadata -----------------------


def test_static_refills_defaults_and_carries_carrier(reader_of: Any) -> None:
    n = _network()
    n.add("Carrier", ["AC", "wind"])
    n.add("Bus", "b0", carrier="AC")
    n.add("Generator", ["g0", "g1"], bus="b0", carrier="wind", p_nom=[1.0, 2.0])
    reader = reader_of(n)

    frame = reader.static("Generator", ["p_nom", "carrier", "capital_cost"])

    assert list(frame.columns) == ["name", "p_nom", "carrier", "capital_cost"]
    assert sorted(zip(frame["name"], frame["p_nom"], strict=True)) == [
        ("g0", 1.0),
        ("g1", 2.0),
    ]
    assert set(frame["carrier"]) == {"wind"}
    assert set(frame["capital_cost"]) == {0.0}


def test_static_without_columns_is_every_attribute_without_bookkeeping(
    reader_of: Any,
) -> None:
    reader = reader_of(dispatch_network())

    frame = reader.static("Link")

    assert frame.columns[0] == "name"
    assert {"p_nom", "carrier", "capital_cost"} <= set(frame.columns)
    assert not {"scenario", "order_key"} & set(frame.columns)


def test_static_refuses_an_unknown_column_and_an_unheld_component(
    reader_of: Any,
) -> None:
    reader = reader_of(dispatch_network())

    with pytest.raises(RecordReadError, match="nonesuch"):
        reader.static("Generator", ["nonesuch"])
    with pytest.raises(ComponentNotFoundError):
        reader.static("Transformerless")


def test_connections_list_roles_in_port_order(reader_of: Any) -> None:
    reader = reader_of(dispatch_network())

    frame = reader.connections("Link")

    assert list(frame.columns) == ["name", "bus", "role", "order_key"]
    conv3 = frame[frame["name"] == "conv3"].sort_values("order_key")
    assert list(conv3["role"]) == ["input", "output", "output"]
    assert list(conv3["order_key"]) == [0, 1, 2]
    assert list(conv3["bus"]) == ["a0", "a1", "h0"]


def test_connections_of_a_held_unconnected_type_are_empty(reader_of: Any) -> None:
    reader = reader_of(dispatch_network())

    frame = reader.connections("Carrier")

    assert frame.empty
    assert list(frame.columns) == ["name", "bus", "role", "order_key"]
    with pytest.raises(ComponentNotFoundError):
        reader.connections("NoSuchType")


def test_members_are_sorted_and_keep_inactive_ones(reader_of: Any) -> None:
    reader = reader_of(dispatch_network())

    assert reader.members("Generator") == ["solarX", "wind1"]
    assert reader.members("Bus") == ["a0", "a1", "a2", "h0", "h1"]


def test_carriers_are_sorted_distinct_and_empty_without_buses(
    reader_of: Any,
) -> None:
    assert reader_of(dispatch_network()).carriers() == ["AC", "H2"]

    bare = _network()
    bare.add("Carrier", "AC")
    assert reader_of(bare).carriers() == []


def test_metadata_decodes_nested_values(reader_of: Any) -> None:
    n = _network()
    n.meta = {"title": "demo", "nested": {"years": [2030, 2040], "flag": True}}

    assert reader_of(n).metadata() == {
        "title": "demo",
        "nested": {"years": [2030, 2040], "flag": True},
    }


# --- the snapshot axis ------------------------------------------------------


def test_snapshots_are_a_datetime_index_on_a_timestamp_axis(reader_of: Any) -> None:
    reader = reader_of(_network())

    snapshots = reader.snapshots()

    assert isinstance(snapshots, pd.DatetimeIndex)
    assert list(snapshots) == list(pd.date_range("2024-01-01", periods=6, freq="h"))


def test_snapshots_are_positional_ints_off_a_timestamp_axis(reader_of: Any) -> None:
    reader = reader_of(_network(pd.RangeIndex(4)))

    snapshots = reader.snapshots()

    assert not isinstance(snapshots, pd.DatetimeIndex)
    assert list(snapshots) == [0, 1, 2, 3]


def test_horizon_ends_one_median_spacing_past_the_last_snapshot(
    reader_of: Any,
) -> None:
    index = pd.DatetimeIndex(
        ["2024-01-01 00:00", "2024-01-01 01:00", "2024-01-01 02:00", "2024-01-01 06:00"]
    )

    assert reader_of(_network(index)).horizon() == {
        "start": "2024-01-01T00:00:00",
        "end": "2024-01-01T07:00:00",
        "count": 4,
    }


def test_horizon_of_a_positional_axis_ends_one_past_the_last(reader_of: Any) -> None:
    assert reader_of(_network(pd.RangeIndex(3))).horizon() == {
        "start": "0",
        "end": "3",
        "count": 3,
    }


def test_horizon_and_steps_of_an_empty_axis_are_empty() -> None:
    empty = pd.DataFrame({"snapshot": pd.DatetimeIndex([])})
    window = Window(is_datetime=True, step="D", start=None, end=None)

    assert horizon(empty, is_datetime=True) is None
    stepped, labels = steps_metadata(empty, window)
    assert stepped == StepAxis(step="D", start=[], weight=[], first=[])
    assert labels == {}


def test_steps_all_is_one_bucket_weighted_by_the_generators_weighting(
    reader_of: Any,
) -> None:
    n = with_weightings(_network())
    reader = reader_of(n)

    steps = reader.steps("all")

    assert steps.step == "all"
    assert steps.start == ["2024-01-01T00:00:00"]
    assert steps.weight == [
        pytest.approx(float(n.snapshot_weightings.generators.sum()))
    ]
    assert steps.first == [pd.Timestamp("2024-01-01")]


def test_steps_default_to_all_and_cut_calendar_buckets(reader_of: Any) -> None:
    index = pd.date_range("2024-01-01 22:00", periods=6, freq="h")
    reader = reader_of(_network(index))

    assert reader.steps().step == "all"
    daily = reader.steps("D")
    assert daily.start == ["2024-01-01T00:00:00", "2024-01-02T00:00:00"]
    assert daily.weight == [2.0, 4.0]
    assert daily.first == [pd.Timestamp("2024-01-01 22:00"), pd.Timestamp("2024-01-02")]


def test_steps_window_filters_a_timestamp_axis(reader_of: Any) -> None:
    reader = reader_of(_network())

    steps = reader.steps(
        "snapshot", pd.Timestamp("2024-01-01 02:00"), pd.Timestamp("2024-01-01 04:00")
    )

    assert steps.start == ["2024-01-01T02:00:00", "2024-01-01T03:00:00"]


def test_effective_step_coerces_off_a_timestamp_axis(reader_of: Any) -> None:
    stamped = reader_of(_network(pd.date_range("2024-01-01", periods=3, freq="h")))
    positional = reader_of(_network(pd.RangeIndex(3)))

    assert [stamped.effective_step(s) for s in (None, "all", "M")] == [
        "all",
        "all",
        "M",
    ]
    assert [positional.effective_step(s) for s in (None, "all", "M")] == [
        "all",
        "all",
        "snapshot",
    ]


def test_steps_off_a_timestamp_axis_coerce_to_snapshot(reader_of: Any) -> None:
    reader = reader_of(_network(pd.RangeIndex(3)))

    coerced = reader.steps("M")
    whole = reader.steps("all")

    assert coerced.step == "snapshot"
    assert coerced.start == ["0", "1", "2"]
    assert coerced.first == [0, 1, 2]
    assert whole.start == ["0"]
    assert whole.weight == [3.0]


def test_weightings_are_exact_per_column(reader_of: Any) -> None:
    n = with_weightings(_network())
    reader = reader_of(n)

    frame = reader.weightings()

    assert list(frame.columns) == [
        "period",
        "snapshot",
        "objective",
        "generators",
        "stores",
    ]
    assert frame["period"].isna().all()
    assert list(frame["snapshot"]) == list(n.snapshots)
    for column in ("objective", "generators", "stores"):
        assert list(frame[column]) == pytest.approx(list(n.snapshot_weightings[column]))


# --- resolving attributes ---------------------------------------------------


def test_resolve_finds_a_manifest_static(reader_of: Any) -> None:
    resolved = reader_of(dispatch_network()).resolve_attribute("Generator", "p_nom")

    assert (resolved.location, resolved.dtype) == ("static", "numeric")
    assert resolved.unit == "MW"
    assert not resolved.time_varying
    assert resolved.aggregation == "mean"


def test_resolve_finds_a_time_varying_input(reader_of: Any) -> None:
    resolved = reader_of(dispatch_network()).resolve_attribute("Generator", "p_max_pu")

    assert resolved.location == "input"
    assert resolved.time_varying
    assert resolved.default == 1.0
    assert resolved.aggregation == "mean"


def test_resolve_sums_energy_units_only(reader_of: Any) -> None:
    n = solved(dispatch_network())
    reader = reader_of(n)

    assert reader.resolve_attribute("Store", "e").aggregation == "sum"
    assert reader.resolve_attribute("Generator", "p").aggregation == "mean"


def test_resolve_finds_a_connection_scoped_attribute(reader_of: Any) -> None:
    resolved = reader_of(dispatch_network()).resolve_attribute("Link", "efficiency")

    assert resolved.connection


def test_resolve_finds_a_frame_only_custom_column(reader_of: Any) -> None:
    n = _network()
    n.add("Carrier", "AC")
    n.add("Bus", "b0", carrier="AC")
    n.add("Generator", "g0", bus="b0", p_nom=1.0)
    n.c.generators.static["rank"] = 3.5
    n.c.generators.static["flavour"] = "sweet"
    reader = reader_of(n)

    rank = reader.resolve_attribute("Generator", "rank")
    flavour = reader.resolve_attribute("Generator", "flavour")

    assert (rank.location, rank.dtype, rank.unit, rank.default) == (
        "static",
        "numeric",
        None,
        None,
    )
    assert flavour.dtype == "categorical"


def test_resolve_finds_a_held_numeric_output_and_not_an_absent_one(
    reader_of: Any, tmp_path: Path
) -> None:
    unsolved = reader_of(dispatch_network())
    with pytest.raises(AttributeNotFoundError):
        unsolved.resolve_attribute("Generator", "p")
    assert unsolved.output_specs("Generator") == {}

    reader = reader_of(solved(dispatch_network()))
    resolved = reader.resolve_attribute("Generator", "p")

    assert (resolved.location, resolved.dtype) == ("output", "numeric")
    assert resolved.time_varying
    assert "p" in reader.output_specs("Generator")
    assert reader.output_specs("Generator")["p"]["unit"] == "MW"


def test_resolve_raises_for_a_missing_component_or_attribute(reader_of: Any) -> None:
    reader = reader_of(dispatch_network())

    with pytest.raises(ComponentNotFoundError):
        reader.resolve_attribute("NoSuchType", "p_nom")
    with pytest.raises(AttributeNotFoundError):
        reader.resolve_attribute("Generator", "nonesuch")
    with pytest.raises(AttributeNotFoundError):
        reader.resolve_attribute("Link", "bus")


# --- attribute values -------------------------------------------------------


def _link_network() -> pypsa.Network:
    """Three Links sharing `p_max_pu` as a series, a scalar and the default."""
    n = _network(pd.date_range("2024-01-01 22:00", periods=6, freq="h"))
    n.add("Carrier", "AC")
    n.add("Bus", ["b0", "b1"], carrier="AC")
    series = pd.Series([1.0, 0.4, 0.7, 0.6, 0.9, 0.3], index=n.snapshots)
    n.add("Link", "lk_series", bus0="b0", bus1="b1", p_nom=20.0, p_max_pu=series)
    n.add("Link", "lk_scalar", bus0="b0", bus1="b1", p_nom=20.0, p_max_pu=0.3)
    n.add("Link", "lk_default", bus0="b0", bus1="b1", p_nom=20.0)
    return n


def test_a_broadcast_row_overrides_the_default_at_every_step(reader_of: Any) -> None:
    reader = reader_of(_link_network())

    result = reader.attribute_values("Link", "p_max_pu", step="snapshot")

    assert result.members == ["lk_default", "lk_scalar", "lk_series"]
    assert result.steps is not None
    assert len(result.values) == 6
    column = {
        name: [row[i] for row in result.values] for i, name in enumerate(result.members)
    }
    assert column["lk_default"] == pytest.approx([1.0] * 6)
    assert column["lk_scalar"] == pytest.approx([0.3] * 6)
    assert column["lk_series"] == pytest.approx([1.0, 0.4, 0.7, 0.6, 0.9, 0.3])


def test_a_stepped_mean_weights_each_bucket_by_its_snapshots(reader_of: Any) -> None:
    reader = reader_of(_link_network())

    result = reader.attribute_values("Link", "p_max_pu", step="D")

    assert result.steps is not None
    assert result.steps.weight == [2.0, 4.0]
    series = result.members.index("lk_series")
    assert [row[series] for row in result.values] == pytest.approx(
        [(1.0 + 0.4) / 2, (0.7 + 0.6 + 0.9 + 0.3) / 4]
    )


def test_step_all_sums_an_energy_attribute_over_the_whole_horizon(
    reader_of: Any,
) -> None:
    n = _link_network()
    reader = reader_of(n)
    resolved = replace(reader.resolve_attribute("Link", "p_max_pu"), unit="MWh")
    names = attributes.members(reader, "Link")
    rows = attributes.member_rows(reader, "Link", resolved, names)

    values = attributes.step_values(
        reader,
        "p_max_pu",
        resolved,
        names,
        rows,
        axis.bucket(reader, "all", None, None),
    )

    dense = n.get_switchable_as_dense("Link", "p_max_pu")
    reference = dense.mul(n.snapshot_weightings.generators, axis=0).sum()
    assert len(values) == 1
    assert values[0] == pytest.approx([float(reference[name]) for name in names])
    # A mean over the 6 snapshots would be 6x smaller.
    assert values[0][names.index("lk_default")] == pytest.approx(6.0)


def test_the_weight_crumb_threshold_scales_with_the_weight() -> None:
    crumb = 5e-9  # float rounding left over from summing coverage

    assert attributes._crumb_threshold(0.5) == pytest.approx(1e-9)
    assert attributes._crumb_threshold(1000.0) == pytest.approx(1e-6)
    scaled = attributes._crumb_threshold(pd.Series([0.25, 1.0, 8760.0]))
    assert scaled.tolist() == pytest.approx([1e-9, 1e-9, 8.76e-6])
    assert crumb > attributes._crumb_threshold(1.0)
    assert crumb < attributes._crumb_threshold(8760.0)
    assert 0.5 > attributes._crumb_threshold(8760.0)


def test_a_non_varying_attribute_reads_one_row_and_no_steps(reader_of: Any) -> None:
    reader = reader_of(_link_network())

    result = reader.attribute_values("Link", "p_nom", step="D")

    assert result.steps is None
    assert result.values == [[20.0, 20.0, 20.0]]


def test_a_categorical_attribute_reads_strings(reader_of: Any) -> None:
    reader = reader_of(dispatch_network())

    result = reader.attribute_values("Generator", "carrier")

    assert result.resolved.dtype == "categorical"
    assert result.values == [["solar", "wind"]]


def _sparse_output_network() -> pypsa.Network:
    n = _network(pd.date_range("2024-01-01", periods=3, freq="h"))
    n.add("Carrier", ["AC", "gas", "expensive", "battery"])
    n.add("Bus", ["b0", "b1"], carrier="AC")
    n.add("Link", ["lk0", "lk1"], bus0="b0", bus1="b1", p_nom=5.0)
    n.add("Generator", "g0", bus="b0", p_nom=100.0, marginal_cost=1.0, carrier="gas")
    n.add(
        "Generator",
        "g1",
        bus="b1",
        p_nom=100.0,
        marginal_cost=100.0,
        carrier="expensive",
    )
    n.add("StorageUnit", ["su0", "su1"], bus="b0", carrier="battery", p_nom=10.0)
    n.add("Load", "load0", bus="b1", p_set=12.0)
    status, condition = n.optimize(solver_name="highs", assign_all_duals=True)
    assert condition == "optimal", status
    if "obj" in n.sub_networks.columns:
        n.sub_networks = n.sub_networks.drop(columns=["obj"])
    return n


@pytest.fixture
def sparse_output() -> pypsa.Network:
    return _sparse_output_network()


def test_a_nan_default_output_with_an_uncovered_step_reads_none(
    sparse_output: pypsa.Network, tmp_path: Path
) -> None:
    n = sparse_output
    path = _record(n, tmp_path)
    gap = n.snapshots[1]
    _drop_rows(path, "outputs/mu_upper.parquet", "entity = ?", ["lk1"])
    _drop_rows(
        path, "outputs/mu_upper.parquet", "entity = ? AND timestep = ?", ["lk0", gap]
    )

    with open_record(path) as reader:
        result = reader.attribute_values("Link", "mu_upper", step="snapshot")

    lk0 = result.members.index("lk0")
    lk1 = result.members.index("lk1")
    assert [row[lk1] for row in result.values] == [None, None, None]
    column = [row[lk0] for row in result.values]
    assert column[1] is None
    assert column[0] is not None
    assert column[0] == pytest.approx(float(n.links_t.mu_upper["lk0"].iloc[0]))


def test_totals_skip_a_nan_default_and_mean_over_covered_weight_only(
    sparse_output: pypsa.Network, tmp_path: Path
) -> None:
    n = sparse_output
    path = _record(n, tmp_path)
    gap = n.snapshots[1]
    _drop_rows(path, "outputs/mu_upper.parquet", "entity = ?", ["lk1"])
    _drop_rows(
        path, "outputs/mu_upper.parquet", "entity = ? AND timestep = ?", ["lk0", gap]
    )
    covered = n.links_t.mu_upper["lk0"].drop(index=gap)
    assert covered.abs().sum() > 0

    with open_record(path) as reader:
        totals = reader.attribute_totals("Link", "mu_upper")

    assert totals[1] is None
    assert totals[0] == pytest.approx(float(covered.mean()))


def test_totals_sum_energy_over_covered_snapshots_only(
    sparse_output: pypsa.Network, tmp_path: Path
) -> None:
    n = sparse_output
    path = _record(n, tmp_path)
    gap = n.snapshots[2]
    _drop_rows(path, "outputs/state_of_charge.parquet", "entity = ?", ["su0"])
    _drop_rows(
        path,
        "outputs/state_of_charge.parquet",
        "entity = ? AND timestep = ?",
        ["su1", gap],
    )

    with open_record(path) as reader:
        totals = reader.attribute_totals("StorageUnit", "state_of_charge")

    assert totals[0] is None
    expected = float(n.storage_units_t.state_of_charge["su1"].drop(index=gap).sum())
    assert totals[1] == pytest.approx(expected)


def test_totals_of_a_non_varying_attribute_equal_its_static_values(
    reader_of: Any,
) -> None:
    reader = reader_of(_link_network())

    assert reader.attribute_totals("Link", "p_nom") == [20.0, 20.0, 20.0]


def test_totals_of_a_varying_attribute_weigh_the_whole_horizon(reader_of: Any) -> None:
    n = with_weightings(_link_network())
    reader = reader_of(n)

    totals = reader.attribute_totals("Link", "p_max_pu")

    weights = n.snapshot_weightings.generators
    expected = float((n.links_t.p_max_pu["lk_series"] * weights).sum() / weights.sum())
    assert totals[2] == pytest.approx(expected)
    assert totals[0] == pytest.approx(1.0)
    assert totals[1] == pytest.approx(0.3)


def test_totals_refuse_a_categorical_attribute(reader_of: Any) -> None:
    with pytest.raises(RecordReadError, match="categorical"):
        reader_of(dispatch_network()).attribute_totals("Generator", "carrier")


# --- ranges, ports, relation ------------------------------------------------


def test_range_reads_a_negative_minimum_from_a_static_column(reader_of: Any) -> None:
    n = _network()
    n.add("Carrier", "AC")
    n.add("Bus", "b0", carrier="AC")
    n.add("Generator", ["g0", "g1"], bus="b0", marginal_cost=[-5.0, 3.0])
    reader = reader_of(n)

    assert reader.attribute_range("Generator", "marginal_cost") == (-5.0, 3.0)


def test_range_reads_a_negative_minimum_from_a_long_view(reader_of: Any) -> None:
    n = _link_network()
    n.links_t.p_min_pu["lk_series"] = [-1.0, -0.5, 0.0, 0.2, 0.4, 0.8]
    reader = reader_of(n)

    low, high = reader.attribute_range("Link", "p_min_pu")

    assert low == pytest.approx(-1.0)
    assert high == pytest.approx(0.8)


def test_range_covers_only_the_components_own_members(reader_of: Any) -> None:
    n = _link_network()
    n.links_t.p_min_pu["lk_series"] = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6]
    n.add("Generator", "g0", bus="b0", p_nom=1.0, p_min_pu=-3.0)
    reader = reader_of(n)

    assert reader.attribute_range("Link", "p_min_pu") == pytest.approx((0.1, 0.6))
    assert reader.attribute_range("Generator", "p_min_pu") == (-3.0, -3.0)


def test_range_is_none_when_no_value_is_held(reader_of: Any) -> None:
    reader = reader_of(dispatch_network())

    assert reader.attribute_range("Generator", "carrier") == (None, None)


def test_port_attribute_returns_the_negative_efficiency_port(reader_of: Any) -> None:
    n = _link_network()
    n.add("Link", "neg", bus0="b0", bus1="b1", p_nom=1.0, efficiency=-0.5)
    reader = reader_of(n)

    frame = reader.port_attribute("Link", "efficiency")

    assert list(frame.columns) == ["name", "bus", "value"]
    negative = frame[frame["value"] < 0]
    assert list(negative["name"]) == ["neg"]
    assert list(negative["bus"]) == ["b1"]
    assert list(negative["value"]) == [-0.5]


def test_relation_pages_with_duckdb_limit(reader_of: Any) -> None:
    reader = reader_of(dispatch_network())

    relation = reader.relation("Bus")
    page = relation.head(2).collect()

    assert relation.collect_schema().names()[0] == "name"
    assert "order_key" not in relation.collect_schema().names()
    assert page.shape[0] == 2
    with pytest.raises(ComponentNotFoundError):
        reader.relation("NoSuchType")


def _bus_names() -> list[str]:
    return ["b1", "b2", "b3", "b4"]


def test_sliced_returns_the_offset_limit_window(reader_of: Any) -> None:
    n = _network()
    for name in _bus_names():
        n.add("Bus", name)
    relation = reader_of(n).relation("Bus")

    page = sliced(relation, offset=1, limit=2).collect()

    assert list(page["name"]) == ["b2", "b3"]


def test_sliced_past_the_end_is_empty(reader_of: Any) -> None:
    n = _network()
    for name in _bus_names():
        n.add("Bus", name)
    relation = reader_of(n).relation("Bus")

    assert sliced(relation, offset=10, limit=2).collect().shape[0] == 0


def test_sliced_stays_lazy_with_the_same_columns(reader_of: Any) -> None:
    n = _network()
    n.add("Bus", "b1")
    relation = reader_of(n).relation("Bus")

    window = sliced(relation, offset=0, limit=1)

    assert window.collect_schema().names() == relation.collect_schema().names()


# --- flatness ---------------------------------------------------------------


def test_a_flat_record_is_flat_and_requires_nothing(reader_of: Any) -> None:
    reader = reader_of(dispatch_network())

    assert reader.flat
    reader.require_flat()


def test_require_flat_raises_on_a_multi_period_record(reader_of: Any) -> None:
    reader = reader_of(multi_period_cost_network())

    assert not reader.flat
    with pytest.raises(FlatRecordRequired):
        reader.require_flat()
    with pytest.raises(FlatRecordRequired):
        reader.attribute_values("Generator", "p_nom")
    with pytest.raises(FlatRecordRequired):
        reader.attribute_totals("Generator", "p_nom")
    with pytest.raises(FlatRecordRequired):
        reader.port_attribute("Link", "efficiency")


def test_require_flat_raises_on_a_stochastic_record(reader_of: Any) -> None:
    n = _network()
    n.add("Carrier", "AC")
    n.add("Bus", "b0", carrier="AC")
    n.add("Generator", "g0", bus="b0", p_nom=1.0)
    n.set_scenarios({"low": 0.5, "high": 0.5})
    reader = reader_of(n)

    assert not reader.flat
    with pytest.raises(FlatRecordRequired):
        reader.attribute_values("Generator", "p_nom")


def test_has_results_is_false_once_the_outputs_are_dropped(tmp_path: Path) -> None:
    path = _record(solved(dispatch_network()), tmp_path)
    with open_record(path) as reader:
        assert reader.has_results

    manifest = path / "manifest.json"
    body = json.loads(manifest.read_text())
    body["results"] = {}
    manifest.write_text(json.dumps(body))
    for file in (path / "outputs").glob("*.parquet"):
        file.unlink()

    with open_record(path) as reader:
        assert not reader.has_results


# --- transmission branches and the SQL door ---------------------------------


def test_transmission_branches_match_the_pypsa_reference(reader_of: Any) -> None:
    n = dispatch_network()
    reader = reader_of(n)

    for carrier in ("AC", "H2"):
        frame = reader.transmission_branches(carrier)
        assert set(zip(frame["component"], frame["name"], strict=True)) == set(
            get_transmission_branches(n, carrier)
        )
    everything = reader.transmission_branches(None)
    assert {"line1", "pipeline1"} <= set(everything["name"])


def test_a_query_failure_is_a_chained_record_error(reader_of: Any) -> None:
    reader = reader_of(pypsa.Network())

    with pytest.raises(RecordReadError) as exc_info:
        reader.query("SELECT * FROM does_not_exist")

    assert exc_info.value.__cause__ is not None


def test_a_non_identifier_attribute_is_rejected_before_building_a_view(
    reader_of: Any,
) -> None:
    reader = reader_of(pypsa.Network())

    with pytest.raises(RecordReadError):
        reader.output_view("bad; DROP TABLE static_Bus; --")


def test_static_accepts_name_among_the_columns(reader_of: Any) -> None:
    reader = reader_of(dispatch_network())

    frame = reader.static("Generator", ["name", "p_nom"])

    assert list(frame.columns) == ["name", "p_nom"]


def test_a_connection_scope_without_connection_rows_raises(
    tmp_path: Path,
) -> None:
    path = _record(_link_network(), tmp_path)
    _drop_rows(path, "groups/connection.parquet", "true", [])

    with open_record(path) as reader:
        with pytest.raises(ComponentNotFoundError):
            reader.attribute_values("Link", "efficiency")
        with pytest.raises(ComponentNotFoundError):
            reader.attribute_totals("Link", "efficiency")


def _port_network() -> pypsa.Network:
    """Links whose efficiencies sit on distinct output buses, plus one generator."""
    n = _network(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", "AC")
    n.add("Bus", ["b0", "b1", "b2"], carrier="AC")
    n.add(
        "Link",
        "two_out",
        bus0="b0",
        bus1="b1",
        bus2="b2",
        p_nom=1.0,
        efficiency=0.8,
        efficiency2=0.2,
    )
    n.add("Link", "plain", bus0="b0", bus1="b1", p_nom=1.0, efficiency=0.5)
    return n


def test_a_connection_scoped_read_keys_each_member_by_its_first_output_port(
    reader_of: Any,
) -> None:
    reader = reader_of(_port_network())

    result = reader.attribute_values("Link", "efficiency")
    totals = reader.attribute_totals("Link", "efficiency")

    assert result.members == ["plain", "two_out"]
    assert result.values == [[0.5, 0.8]]
    assert totals == [0.5, 0.8]


def test_attribute_values_window_cuts_the_steps(reader_of: Any) -> None:
    reader = reader_of(_link_network())

    result = reader.attribute_values(
        "Link",
        "p_max_pu",
        step="snapshot",
        start=pd.Timestamp("2024-01-01 23:00"),
        end=pd.Timestamp("2024-01-02 01:00"),
    )

    assert result.steps is not None
    assert len(result.values) == 2
    series = result.members.index("lk_series")
    assert [row[series] for row in result.values] == pytest.approx([0.4, 0.7])


def test_range_of_a_varying_attribute_nothing_stores_is_none(reader_of: Any) -> None:
    reader = reader_of(_link_network())

    assert reader.attribute_range("Link", "p_min_pu") == (None, None)
