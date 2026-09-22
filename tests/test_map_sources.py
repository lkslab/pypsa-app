"""The map source catalog, built on the record door's manifest metadata.

This file's first section exercises the record door itself -
`RecordSQL.attribute_specs`/`static_columns` - directly against a record
written to a temp directory, no HTTP and no app/DB fixtures: pure metadata
reads over `record.schema` and a frame's own columns. A hand-built network is
written as a record with `write_network_record`, in the style of
`tests/test_map_metrics.py`, but kept local since nothing here needs a
`Network` row or a running app.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import duckdb
import pandas as pd
import pypsa
import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.networks import router as networks_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Network
from pypsa_app.backend.services.map.catalog import (
    _static_entry,
    network_map_sources,
    network_source_values,
)
from pypsa_app.backend.services.record import (
    ComponentNotFoundError,
    RecordSQL,
    record_sql,
    write_network_record,
)
from pypsa_app.backend.services.statistics.sources import (
    UnknownSourceError,
    member_rows,
    resolve_source,
    time_varying_values,
)
from pypsa_app.backend.services.statistics.time import Window
from tests.helpers.networks import solved, write_record_network

if TYPE_CHECKING:
    import uuid

    import httpx
    from fastapi import FastAPI

# --- record-door section: manifest specs and static column schema ---------


def _catalog_network() -> pypsa.Network:
    """A small network exercising every source-spec shape the catalog needs.

    `Bus.country` is a custom column the pypsa registry has no entry for
    (mirroring `ac_dc_meshed`'s `Bus.country`): frame-only, absent from the
    manifest. `Generator.efficiency` is connection-scoped (`bus="connection"`
    in the registry, since it is a per-port attribute) and time-varying.
    `Generator.p_nom` is an ordinary static attribute, `Generator.p_max_pu`
    is time-varying but component-scoped.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Bus", ["b0", "b1"])
    n.buses["country"] = ["DE", "FR"]
    n.add("Line", "l0", bus0="b0", bus1="b1", x=0.1, r=0.01, s_nom=100.0)
    n.add("Load", "load0", bus="b1", p_set=1.0)
    n.add(
        "Generator",
        "g0",
        bus="b0",
        p_nom=10.0,
        marginal_cost=1.0,
        efficiency=0.9,
    )
    return n


@pytest.fixture
def record_path(tmp_path: Path) -> Path:
    path = tmp_path / "record"
    write_network_record(_catalog_network(), path)
    return path


def test_a_static_manifest_attribute_reports_unit_default_and_time_varying(
    record_path: Path,
) -> None:
    with record_sql(record_path) as sql:
        specs = sql.attribute_specs("Generator")

    spec = specs["p_nom"]
    assert spec["dtype"] == "DOUBLE"
    assert spec["default"] == 0.0
    assert spec["unit"] == "MW"
    assert spec["time_varying"] is False
    assert spec["connection"] is False


def test_a_time_varying_manifest_attribute_is_flagged(record_path: Path) -> None:
    with record_sql(record_path) as sql:
        specs = sql.attribute_specs("Generator")

    assert specs["p_max_pu"]["time_varying"] is True


def test_a_connection_scoped_attribute_is_flagged(record_path: Path) -> None:
    with record_sql(record_path) as sql:
        specs = sql.attribute_specs("Generator")

    assert specs["efficiency"]["connection"] is True


def test_a_time_varying_attributes_dtype_is_what_the_long_view_serves(
    record_path: Path,
) -> None:
    """`efficiency` is varying, and PyPSA's registry declares it VARCHAR-typed
    (`"static or series"`), but `RecordSQL.attribute()`'s long view always
    casts `value` to DOUBLE - so the reported `dtype` must be `"DOUBLE"`, not
    the manifest's raw declaration, or a numeric-only catalog build would
    wrongly drop it.
    """
    with record_sql(record_path) as sql:
        specs = sql.attribute_specs("Generator")

    assert specs["efficiency"]["dtype"] == "DOUBLE"


def test_a_custom_frame_only_column_is_static_but_not_a_manifest_attribute(
    record_path: Path,
) -> None:
    with record_sql(record_path) as sql:
        columns = sql.static_columns("Bus")
        specs = sql.attribute_specs("Bus")

    assert columns["country"] == "VARCHAR"
    assert "country" not in specs


def test_static_columns_excludes_bookkeeping_columns(record_path: Path) -> None:
    with record_sql(record_path) as sql:
        columns = sql.static_columns("Bus")

    assert "name" not in columns
    assert "scenario" not in columns
    assert "order_key" not in columns
    assert columns["v_nom"] == "DOUBLE"


def test_an_undeclared_type_gives_an_empty_attribute_spec_mapping(
    record_path: Path,
) -> None:
    with record_sql(record_path) as sql:
        assert sql.attribute_specs("StorageUnit") == {}


def test_an_undeclared_type_raises_from_static_columns(record_path: Path) -> None:
    with record_sql(record_path) as sql, pytest.raises(ComponentNotFoundError):
        sql.static_columns("StorageUnit")


# --- catalog section: network_map_sources -----------------------------------


def test_country_is_listed_as_categorical_static_without_a_unit(
    record_path: Path,
) -> None:
    sources = network_map_sources(record_path)
    country = next(e for e in sources["columns"]["Bus"] if e["name"] == "country")

    assert country["location"] == "static"
    assert country["dtype"] == "categorical"
    assert country["unit"] is None


def test_a_static_column_with_no_negative_default_or_value_is_unsigned(
    record_path: Path,
) -> None:
    sources = network_map_sources(record_path)
    v_nom = next(e for e in sources["columns"]["Bus"] if e["name"] == "v_nom")

    assert v_nom["dtype"] == "numeric"
    assert v_nom["signed"] is False


def test_the_bus_topology_attribute_never_appears_as_a_column(
    record_path: Path,
) -> None:
    sources = network_map_sources(record_path)
    names = {entry["name"] for entry in sources["columns"]["Line"]}

    assert "bus" not in names


def test_an_unsolved_record_reports_no_output_columns(record_path: Path) -> None:
    sources = network_map_sources(record_path)

    assert sources["has_results"] is False
    for entries in sources["columns"].values():
        assert all(entry["location"] != "output" for entry in entries)


def test_an_unsolved_record_keeps_the_statistics_needs_results_flags(
    record_path: Path,
) -> None:
    sources = network_map_sources(record_path)
    bus_stats = {e["name"]: e for e in sources["statistics"]["bus"]}
    branch_stats = {e["name"]: e for e in sources["statistics"]["branch"]}

    assert bus_stats["installed_capacity"]["needs_results"] is False
    assert bus_stats["optimal_capacity"]["needs_results"] is True
    assert bus_stats["expanded_capacity"]["needs_results"] is True
    assert bus_stats["capex"]["needs_results"] is True
    assert bus_stats["energy_balance"]["needs_results"] is True
    assert branch_stats["nominal_capacity"]["needs_results"] is False
    assert branch_stats["optimal_capacity"]["needs_results"] is True
    assert branch_stats["expanded_capacity"]["needs_results"] is True
    assert branch_stats["flow"]["needs_results"] is True


def test_statistics_are_listed_in_a_fixed_order(record_path: Path) -> None:
    sources = network_map_sources(record_path)

    assert [e["name"] for e in sources["statistics"]["bus"]] == [
        "installed_capacity",
        "optimal_capacity",
        "expanded_capacity",
        "capex",
        "energy_balance",
    ]
    assert [e["name"] for e in sources["statistics"]["branch"]] == [
        "nominal_capacity",
        "optimal_capacity",
        "expanded_capacity",
        "flow",
    ]


def test_columns_are_sorted_by_name(record_path: Path) -> None:
    sources = network_map_sources(record_path)
    names = [e["name"] for e in sources["columns"]["Bus"]]

    assert names == sorted(names)


def test_a_timestamp_static_column_is_categorical_not_numeric(tmp_path: Path) -> None:
    """A DuckDB type outside the numeric whitelist (here `TIMESTAMP`) must read
    as categorical - a blacklist keying off `{VARCHAR, BOOLEAN}` would instead
    call it numeric, MIN-scan it, and hand back a nonsense `clean_float` default.
    """
    n = _catalog_network()
    n.buses["commissioned"] = pd.to_datetime(["2020-01-01", "2021-01-01"])
    path = tmp_path / "record"
    write_network_record(n, path)

    sources = network_map_sources(path)

    entry = next(e for e in sources["columns"]["Bus"] if e["name"] == "commissioned")
    assert entry["dtype"] == "categorical"
    assert entry["signed"] is False


def test_a_static_column_name_needing_quoting_does_not_break_the_catalog(
    tmp_path: Path,
) -> None:
    """A space and a DuckDB reserved word (`order`) both need identifier
    quoting to survive interpolation into the `MIN(...)` scan - unquoted,
    either breaks the whole catalog with a parse error.
    """
    n = _catalog_network()
    n.buses["bus type"] = [-1.0, 2.0]
    n.buses["order"] = [3.0, 4.0]
    path = tmp_path / "record"
    write_network_record(n, path)

    sources = network_map_sources(path)  # must not raise

    names = {e["name"] for e in sources["columns"]["Bus"]}
    assert {"bus type", "order"} <= names
    entry = next(e for e in sources["columns"]["Bus"] if e["name"] == "bus type")
    # The quoted MIN scan still catches a genuine negative value.
    assert entry["signed"] is True


def test_a_static_column_name_carrying_a_sql_payload_is_inert(
    tmp_path: Path,
) -> None:
    """A malicious column name must not execute as SQL - DuckDB's Python
    `execute` runs a whole multi-statement string, so an unquoted name closing
    the `MIN(...)` early and appending a second statement would actually run
    it. Proven here by a payload that drops the very view it targets.
    """
    n = _catalog_network()
    payload = "x) FROM static_Bus; DROP TABLE static_Bus; --"
    n.buses[payload] = [1.0, 2.0]
    path = tmp_path / "record"
    write_network_record(n, path)

    sources = network_map_sources(path)  # must not raise, must not drop anything

    with record_sql(path) as sql:
        untouched = sql.query(f"SELECT COUNT(*) AS n FROM {sql.static('Bus')}")
        assert untouched["n"].iloc[0] == 2

    names = {e["name"] for e in sources["columns"]["Bus"]}
    assert payload in names


def test_a_negative_default_alone_marks_a_static_source_signed() -> None:
    """`_static_entry`'s default-only branch, isolated from the MIN scan: every
    value the record actually holds is non-negative, only the manifest/registry
    default is.
    """
    entry = _static_entry("x", kind="numeric", unit=None, default=-1.0, min_value=5.0)

    assert entry["signed"] is True


def test_a_non_negative_default_and_value_leaves_a_static_source_unsigned() -> None:
    entry = _static_entry("x", kind="numeric", unit=None, default=0.0, min_value=5.0)

    assert entry["signed"] is False


def _dispatch_network() -> pypsa.Network:
    """Two AC buses, a line and a controllable link between them.

    `b0` carries a load its own generator cannot cover on its own, so the
    optimizer routes power such that `Bus.p` at `b0` comes out negative -
    exercising the long-source MIN scan `signed` reads from. `lk0`'s
    `p_min_pu` is pinned to -1 (a static override, not a snapshot series): the
    manifest default for `Link.p_min_pu` is 0.0, not negative, so this is a
    genuinely negative *value* row in the record's `input_p_min_pu` long view,
    not the default-negative branch (that one is covered directly against
    `_static_entry`, isolated from any MIN scan).
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "gas", "wind"])
    n.add("Bus", ["b0", "b1"], carrier="AC")
    n.add("Line", "l0", bus0="b0", bus1="b1", x=0.1, r=0.01, s_nom=100.0)
    n.add(
        "Link",
        "lk0",
        bus0="b1",
        bus1="b0",
        p_nom=50.0,
        p_min_pu=-1.0,
        carrier="wind",
    )
    n.add("Generator", "g0", bus="b0", p_nom=2.0, marginal_cost=10.0, carrier="gas")
    n.add("Generator", "g1", bus="b1", p_nom=50.0, marginal_cost=1.0, carrier="gas")
    n.add("Load", "load0", bus="b0", p_set=10.0)
    return n


@pytest.fixture
def dispatch_record_path(tmp_path: Path) -> Path:
    path = tmp_path / "dispatch-record"
    write_network_record(solved(_dispatch_network()), path)
    return path


def test_marginal_price_is_a_mean_time_varying_output_source(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path)
    entry = next(e for e in sources["columns"]["Bus"] if e["name"] == "marginal_price")

    assert entry["location"] == "output"
    assert entry["unit"] == "currency/MWh"
    assert entry["aggregation"] == "mean"
    assert entry["time_varying"] is True
    assert entry["needs_results"] is True


def test_negative_dispatch_marks_the_bus_power_output_signed(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path)
    entry = next(e for e in sources["columns"]["Bus"] if e["name"] == "p")

    assert entry["signed"] is True


def test_a_link_pinned_to_a_negative_p_min_pu_is_signed(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path)
    entry = next(e for e in sources["columns"]["Link"] if e["name"] == "p_min_pu")

    assert entry["signed"] is True


def test_non_numeric_output_attributes_never_appear_even_when_the_record_holds_them(
    dispatch_record_path: Path,
) -> None:
    sources = network_map_sources(dispatch_record_path)
    with record_sql(dispatch_record_path) as sql:
        # Confirms the fixture actually exercises the exclusion: these are
        # genuinely in the record's outputs, just not numeric.
        assert {"control", "generator", "sub_network"} <= sql.outputs

    names = {entry["name"] for entry in sources["columns"]["Bus"]}
    assert not ({"control", "generator", "sub_network"} & names)


# --- values service section ---------------------------------------------
#
# `network_source_values` is exercised for parity against the in-memory
# network a record is written from: the component's own static frame for a
# static source, `n.<component>_t.<attr>` resampled with pandas for a
# time-varying one.


# --- static parity: reuses `record_path` (`_catalog_network`, unsolved) ----


def test_static_line_s_nom_equals_the_component_frame(record_path: Path) -> None:
    n = _catalog_network()
    result = network_source_values(
        record_path, "Line", "s_nom", step=None, start=None, end=None
    )

    assert result["time_varying"] is False
    assert result["steps"] is None
    assert result["name"] == sorted(n.lines.index)
    assert result["values"] == [
        [pytest.approx(v) for v in n.lines.loc[result["name"], "s_nom"]]
    ]


def test_static_bus_country_equals_the_component_frame(record_path: Path) -> None:
    n = _catalog_network()
    result = network_source_values(
        record_path, "Bus", "country", step=None, start=None, end=None
    )

    assert result["dtype"] == "categorical"
    assert result["time_varying"] is False
    assert result["name"] == sorted(n.buses.index)
    assert result["values"] == [list(n.buses.loc[result["name"], "country"])]


# --- connection scoping: a three-port and a two-port Link -------------


def _connection_network() -> pypsa.Network:
    """A three-port and a two-port Link, sharing the `efficiency` attribute.

    `conv3`'s `efficiency`/`efficiency2` fold into one manifest attribute
    keyed per output bus (datarecord's own `bus="connection"` scoping), and
    the canonical (first output, lowest connection `order_key`) port must
    read back the same value `n.links.efficiency` reports - the
    `bus1`-relative one, never `efficiency2`'s `bus2` value.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "H2"])
    n.add("Bus", ["a0", "a1"], carrier="AC")
    n.add("Bus", "h0", carrier="H2")
    n.add(
        "Link",
        "conv3",
        bus0="a0",
        bus1="a1",
        bus2="h0",
        p_nom=5.0,
        efficiency=0.5,
        efficiency2=0.3,
    )
    n.add("Link", "plain", bus0="a0", bus1="a1", p_nom=5.0, efficiency=0.9)
    return n


@pytest.fixture
def connection_record_path(tmp_path: Path) -> Path:
    path = tmp_path / "connection-record"
    write_network_record(_connection_network(), path)
    return path


def test_link_efficiency_matches_the_component_frame(
    connection_record_path: Path,
) -> None:
    n = _connection_network()
    result = network_source_values(
        connection_record_path, "Link", "efficiency", step=None, start=None, end=None
    )

    assert result["time_varying"] is True
    expected = n.links["efficiency"].to_dict()
    for row in result["values"]:
        actual = dict(zip(result["name"], row, strict=True))
        assert actual == pytest.approx(expected)


# --- output/aggregation parity and sparse `p_max_pu` fixtures -----------


def _values_dispatch_network(*, snapshots: pd.DatetimeIndex) -> pypsa.Network:
    """One Line and three parallel Links sharing `p_max_pu` in three shapes.

    `lk_series` carries a genuine per-snapshot override, `lk_scalar` a
    scalar (broadcast) override, `lk_default` none at all - the sparse
    fixtures the values service must coalesce (`per-snapshot row, broadcast
    row, default`) correctly. `lk_default` alone can always cover `load1`
    (`p_nom=20` against a peak demand of 5), so the other two may sit idle.
    """
    n = pypsa.Network()
    n.set_snapshots(snapshots)
    n.add("Carrier", ["AC", "gas"])
    n.add("Bus", ["b0", "b1"], carrier="AC")
    n.add("Line", "l0", bus0="b0", bus1="b1", s_nom=100.0, x=0.1, r=0.01)
    n.add(
        "Link",
        "lk_series",
        bus0="b0",
        bus1="b1",
        p_nom=20.0,
        p_max_pu=pd.Series([1.0, 0.4, 0.7, 0.6, 0.9, 0.3], index=n.snapshots),
    )
    n.add(
        "Link",
        "lk_scalar",
        bus0="b0",
        bus1="b1",
        p_nom=20.0,
        p_max_pu=0.3,
        efficiency=0.8,
    )
    n.add("Link", "lk_default", bus0="b0", bus1="b1", p_nom=20.0)
    n.add("Generator", "g0", bus="b0", p_nom=100.0, marginal_cost=1.0, carrier="gas")
    n.add(
        "Load",
        "load1",
        bus="b1",
        p_set=pd.Series([1.0, 3.0, 5.0, 2.0, 4.0, 1.5], index=n.snapshots),
    )
    return n


@pytest.fixture
def dispatch_values_network() -> pypsa.Network:
    """Six hourly snapshots from 22:00, so a `D` step carries weights [2, 4]."""
    n = _values_dispatch_network(
        snapshots=pd.date_range("2024-01-01 22:00", periods=6, freq="h")
    )
    return solved(n)


@pytest.fixture
def dispatch_values_record_path(
    tmp_path: Path, dispatch_values_network: pypsa.Network
) -> Path:
    path = tmp_path / "dispatch-values-record"
    write_network_record(dispatch_values_network, path)
    return path


def test_link_p0_daily_means_match_the_resampled_reference(
    dispatch_values_record_path: Path, dispatch_values_network: pypsa.Network
) -> None:
    result = network_source_values(
        dispatch_values_record_path, "Link", "p0", step="D", start=None, end=None
    )
    reference = dispatch_values_network.links_t.p0.resample("D").mean()

    assert result["aggregation"] == "mean"
    assert result["steps"]["start"] == [ts.isoformat() for ts in reference.index]
    assert result["name"] == sorted(dispatch_values_network.links.index)
    for step_idx in range(len(reference.index)):
        for member_idx, name in enumerate(result["name"]):
            expected = float(reference.iloc[step_idx][name])
            assert result["values"][step_idx][member_idx] == pytest.approx(
                expected, abs=1e-6
            )


def test_bus_marginal_price_daily_means_match_the_resampled_reference(
    dispatch_values_record_path: Path, dispatch_values_network: pypsa.Network
) -> None:
    result = network_source_values(
        dispatch_values_record_path,
        "Bus",
        "marginal_price",
        step="D",
        start=None,
        end=None,
    )
    reference = dispatch_values_network.buses_t.marginal_price.resample("D").mean()

    assert result["aggregation"] == "mean"
    assert result["name"] == sorted(dispatch_values_network.buses.index)
    for step_idx in range(len(reference.index)):
        for member_idx, name in enumerate(result["name"]):
            expected = float(reference.iloc[step_idx][name])
            assert result["values"][step_idx][member_idx] == pytest.approx(
                expected, abs=1e-6
            )


def test_step_all_returns_the_whole_horizon_mean_for_a_mean_source(
    dispatch_values_record_path: Path, dispatch_values_network: pypsa.Network
) -> None:
    result = network_source_values(
        dispatch_values_record_path,
        "Link",
        "p_max_pu",
        step="all",
        start=None,
        end=None,
    )
    reference = dispatch_values_network.get_switchable_as_dense(
        "Link", "p_max_pu"
    ).mean()

    assert result["aggregation"] == "mean"
    assert result["steps"] is not None
    assert result["steps"]["start"] == [
        dispatch_values_network.snapshots[0].isoformat()
    ]
    assert result["steps"]["weight"] == [6.0]
    for member_idx, name in enumerate(result["name"]):
        assert result["values"][0][member_idx] == pytest.approx(
            float(reference[name]), abs=1e-6
        )


def test_step_all_returns_the_whole_horizon_sum_for_a_sum_source(
    dispatch_values_record_path: Path, dispatch_values_network: pypsa.Network
) -> None:
    """`network_source_values`'s catalog gate gives every MAP_COMPONENTS
    numeric output attribute a mean-rule unit (`MW`), so a sum-rule (`MWh`)
    source is exercised directly against `time_varying_values` with a
    forced-`MWh` `ResolvedSource` built from `p0`'s real resolution - the
    sum-vs-mean branch itself neither knows nor cares what the true unit of
    `p0` is.
    """
    member_names = sorted(dispatch_values_network.links.index)
    with record_sql(dispatch_values_record_path) as sql:
        resolved = resolve_source(sql, "Link", "p0")
        forced = replace(resolved, unit="MWh")
        rows = member_rows(sql, "Link", forced, member_names)
        window = Window(is_datetime=True, step="all", start=None, end=None)
        steps_meta, values = time_varying_values(
            sql, "p0", forced, member_names, rows, window
        )
    reference = dispatch_values_network.links_t.p0.sum()

    assert steps_meta["start"] == [dispatch_values_network.snapshots[0].isoformat()]
    assert steps_meta["weight"] == [6.0]
    for member_idx, name in enumerate(member_names):
        assert values[0][member_idx] == pytest.approx(float(reference[name]), abs=1e-6)


def test_a_windowed_request_matches_the_windows_resample(
    dispatch_values_record_path: Path, dispatch_values_network: pypsa.Network
) -> None:
    snapshots = list(dispatch_values_network.snapshots)
    start, end = snapshots[1], snapshots[4]

    result = network_source_values(
        dispatch_values_record_path,
        "Link",
        "p0",
        step="snapshot",
        start=start,
        end=end,
    )
    reference = dispatch_values_network.links_t.p0.loc[snapshots[1:4]]

    assert result["steps"]["start"] == [ts.isoformat() for ts in snapshots[1:4]]
    for step_idx, ts in enumerate(snapshots[1:4]):
        for member_idx, name in enumerate(result["name"]):
            assert result["values"][step_idx][member_idx] == pytest.approx(
                float(reference.loc[ts, name]), abs=1e-6
            )


def test_a_member_without_p_max_pu_overrides_reads_the_manifest_default(
    dispatch_values_record_path: Path,
) -> None:
    result = network_source_values(
        dispatch_values_record_path,
        "Link",
        "p_max_pu",
        step="snapshot",
        start=None,
        end=None,
    )
    index = result["name"].index("lk_default")

    assert all(row[index] == pytest.approx(1.0) for row in result["values"])


def test_a_scalar_broadcast_member_reads_its_own_value_at_every_step(
    dispatch_values_record_path: Path,
) -> None:
    result = network_source_values(
        dispatch_values_record_path,
        "Link",
        "p_max_pu",
        step="snapshot",
        start=None,
        end=None,
    )
    index = result["name"].index("lk_scalar")

    assert all(row[index] == pytest.approx(0.3) for row in result["values"])


def test_a_per_snapshot_series_member_matches_its_own_series(
    dispatch_values_record_path: Path, dispatch_values_network: pypsa.Network
) -> None:
    result = network_source_values(
        dispatch_values_record_path,
        "Link",
        "p_max_pu",
        step="snapshot",
        start=None,
        end=None,
    )
    index = result["name"].index("lk_series")
    expected = list(dispatch_values_network.links_t.p_max_pu["lk_series"])

    actual = [row[index] for row in result["values"]]
    assert actual == pytest.approx(expected)


# --- a member missing its output row entirely --------------------------


def _output_sparse_network() -> pypsa.Network:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "gas"])
    n.add("Bus", ["b0", "b1"], carrier="AC")
    n.add(
        "Link",
        "lk_ext",
        bus0="b0",
        bus1="b1",
        p_nom=5.0,
        p_nom_extendable=True,
        p_nom_max=5.0,
        capital_cost=1.0,
    )
    n.add("Link", "lk_plain", bus0="b0", bus1="b1", p_nom=100.0)
    n.add("Generator", "g0", bus="b0", p_nom=50.0, marginal_cost=1.0, carrier="gas")
    n.add("Load", "load0", bus="b1", p_set=20.0)
    return n


def _drop_output_rows(record_path: Path, attribute: str, name: str) -> None:
    """Delete every `name` row from `record_path`'s `outputs/<attribute>.parquet`.

    A test-only surgical rewrite (in the style of
    `tests.helpers.networks.rewrite_snapshot_axis_as_positions`): pypsa's own dense
    result frames always carry a row for every member (even inactive or
    non-extendable ones), so a genuinely row-less member can only be
    produced by editing the record directly.
    """
    con = duckdb.connect()
    file = record_path / "outputs" / f"{attribute}.parquet"
    frame = con.execute(
        f"SELECT * FROM read_parquet('{file}') WHERE name != ?", [name]
    ).fetchdf()
    con.register("_tmp", frame)
    con.execute(f"COPY _tmp TO '{file}' (FORMAT PARQUET)")
    con.unregister("_tmp")


@pytest.fixture
def output_sparse_record_path(tmp_path: Path) -> Path:
    n = _output_sparse_network()
    _status, condition = n.optimize(solver_name="highs", assign_all_duals=True)
    assert condition == "optimal", condition
    if "obj" in n.sub_networks.columns:
        n.sub_networks = n.sub_networks.drop(columns=["obj"])
    path = tmp_path / "output-sparse-record"
    write_network_record(n, path)
    _drop_output_rows(path, "mu_upper", "lk_plain")
    return path


def test_a_member_missing_its_output_row_reads_the_registry_default_not_zero(
    output_sparse_record_path: Path,
) -> None:
    """`Link.mu_upper`'s registry default is NaN, never 0 - a member with no
    row at all (`lk_plain`, surgically stripped) must read `None`
    (`clean_float(nan)`), not silently fall back to a plain 0.
    """
    result = network_source_values(
        output_sparse_record_path, "Link", "mu_upper", step=None, start=None, end=None
    )
    index = result["name"].index("lk_plain")

    assert all(row[index] is None for row in result["values"])
    # The fixture actually exercises the fallback: `lk_ext` kept its real,
    # non-null rows.
    kept_index = result["name"].index("lk_ext")
    assert all(row[kept_index] is not None for row in result["values"])


@pytest.fixture
def all_nan_dual_record_path(tmp_path: Path) -> Path:
    """`lk_plain`'s `mu_upper` present at every snapshot, but NULL-valued.

    Unlike `output_sparse_record_path`, no surgery is needed: pypsa itself
    writes an all-NaN `_t` column for a dual it never assigned, and the
    record stores that as a NULL `value` in an otherwise ordinary,
    per-snapshot row - the row is present, just NULL, which is a different
    shape than a genuinely absent row and must coalesce the same way.
    """
    n = _output_sparse_network()
    _status, condition = n.optimize(solver_name="highs", assign_all_duals=True)
    assert condition == "optimal", condition
    n.links_t.mu_upper["lk_plain"] = float("nan")
    if "obj" in n.sub_networks.columns:
        n.sub_networks = n.sub_networks.drop(columns=["obj"])
    path = tmp_path / "all-nan-dual-record"
    write_network_record(n, path)
    return path


def test_a_member_with_an_all_nan_dual_reads_the_registry_default_not_zero(
    all_nan_dual_record_path: Path,
) -> None:
    """A NULL-valued per-snapshot row must fall through the coalesce like a
    genuinely absent one, not read as 0. `SUM` skips a NULL `value` while
    `COUNT(*)` still counts the row as covered - without excluding NULLs from
    the covered set, that zeroes the (step_weight - covered_count) fallback
    term for a step that is actually fully uncovered, reading 0.0 instead of
    `Link.mu_upper`'s NaN (-> `None`) registry default.
    """
    result = network_source_values(
        all_nan_dual_record_path, "Link", "mu_upper", step=None, start=None, end=None
    )
    index = result["name"].index("lk_plain")

    assert all(row[index] is None for row in result["values"])
    kept_index = result["name"].index("lk_ext")
    assert all(row[kept_index] is not None for row in result["values"])


# --- a non-timestamp snapshot axis ---------------------------------------


def _rewrite_axis_as_positions(record_path: Path) -> None:
    """Replace a record's timestamp snapshot axis with 0-based integer positions.

    Mirrors `tests.helpers.networks.rewrite_snapshot_axis_as_positions`: every
    parquet file carrying a `snapshot` column is rewritten consistently, so
    the record reads as though solved against a non-timestamp axis.
    """
    con = duckdb.connect()
    dim_file = record_path / "dims" / "snapshots.parquet"
    mapping = con.execute(
        "SELECT snapshot, row_number() OVER (ORDER BY snapshot) - 1 AS pos "
        f"FROM read_parquet('{dim_file}')"
    ).fetchdf()
    position_of = dict(zip(mapping["snapshot"], mapping["pos"], strict=True))

    def _rewrite(path: Path, *, as_int: bool) -> None:
        frame = con.execute(f"SELECT * FROM read_parquet('{path}')").fetchdf()
        if "snapshot" not in frame.columns:
            return
        frame["snapshot"] = frame["snapshot"].map(position_of)
        if as_int:
            frame["snapshot"] = frame["snapshot"].astype("int64")
        con.register("_tmp", frame)
        con.execute(f"COPY _tmp TO '{path}' (FORMAT PARQUET)")
        con.unregister("_tmp")

    _rewrite(dim_file, as_int=True)
    for sub in ("inputs", "outputs"):
        subdir = record_path / sub
        if subdir.exists():
            for file in subdir.glob("*.parquet"):
                _rewrite(file, as_int=False)


def test_a_non_timestamp_axis_coerces_the_step_to_snapshot(
    dispatch_record_path: Path,
) -> None:
    _rewrite_axis_as_positions(dispatch_record_path)

    result = network_source_values(
        dispatch_record_path, "Bus", "p", step="D", start=None, end=None
    )

    assert result["datetime"] is False
    assert result["step"] == "snapshot"
    assert result["horizon"] == {"start": "0", "end": "2", "count": 2}

    all_result = network_source_values(
        dispatch_record_path, "Bus", "p", step="all", start=None, end=None
    )
    assert all_result["step"] == "all"
    assert all_result["steps"] is not None
    assert all_result["steps"]["start"] == ["0"]
    assert all_result["steps"]["weight"] == [2.0]


# --- validation: component and source resolution, injection safety ------


def test_an_absent_component_type_is_a_component_not_found_error(
    record_path: Path,
) -> None:
    with pytest.raises(ComponentNotFoundError):
        network_source_values(
            record_path, "Transformer", "s_nom", step=None, start=None, end=None
        )


def test_a_component_outside_map_components_is_a_component_not_found_error(
    record_path: Path,
) -> None:
    with pytest.raises(ComponentNotFoundError):
        network_source_values(
            record_path, "Generator", "p_nom", step=None, start=None, end=None
        )


def test_an_unknown_source_name_is_an_unknown_source_error(record_path: Path) -> None:
    with pytest.raises(UnknownSourceError):
        network_source_values(
            record_path, "Bus", "nonesuch", step=None, start=None, end=None
        )


def test_a_statistics_name_is_not_a_resolvable_source(record_path: Path) -> None:
    with pytest.raises(UnknownSourceError):
        network_source_values(
            record_path, "Bus", "installed_capacity", step=None, start=None, end=None
        )


def test_an_injection_shaped_source_name_never_reaches_sql(
    record_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`RecordSQL.query` is the record door's one SQL-execution method (see
    `record.py`). Spying on it directly proves the payload is rejected by
    `resolve_source`'s own name checks before any statement is built, rather
    than merely failing to have an observable side effect (a fresh
    `record_sql` always reopens the same immutable parquet, so a "row count
    unchanged" assertion would pass even if the payload *had* reached SQL).
    """
    executed: list[str] = []
    original_query = RecordSQL.query

    def _spy(
        self: RecordSQL, sql: str, params: dict[str, object] | None = None
    ) -> pd.DataFrame:
        executed.append(sql)
        return original_query(self, sql, params)

    monkeypatch.setattr(RecordSQL, "query", _spy)
    payload = "p; DROP TABLE x"

    with pytest.raises(UnknownSourceError):
        network_source_values(
            record_path, "Bus", payload, step=None, start=None, end=None
        )

    # `resolve_source` rejects the payload from `attribute_specs`/
    # `static_columns`/`outputs` membership alone - none of which route
    # through `RecordSQL.query` - so the spy sees no traffic at all here.
    # The real assertion is that the payload never appears in any of it.
    assert not any(payload in sql for sql in executed)


def test_an_output_source_on_an_unsolved_record_is_unknown(record_path: Path) -> None:
    with pytest.raises(UnknownSourceError):
        network_source_values(record_path, "Bus", "p", step=None, start=None, end=None)


# --- HTTP wiring: GET .../map/sources and GET .../map/values --------------
#
# Thin-adapter checks only: the route mounts, parses its query params, applies
# the shared `record_missing` 404 guard, and serializes exactly what the
# service already returns. The service's own behavior (catalog contents,
# value semantics) is covered above and in `services/map/catalog.py`'s other
# test sections - not re-verified here.


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((networks_router, "/networks"))


@dataclass(frozen=True)
class SourcesClient:
    client: TestClient
    network_id: uuid.UUID

    def sources(self) -> httpx.Response:
        return self.client.get(f"/networks/{self.network_id}/map/sources")

    def values(self, **params: Any) -> httpx.Response:
        path = f"/networks/{self.network_id}/map/values"
        return self.client.get(path, params=params)


def _record_path_of(network_id: uuid.UUID) -> Path:
    with new_session() as db:
        row = db.get(Network, network_id)
        return Path(row.record_path)


@pytest.fixture
def http_client(app: FastAPI, tmp_path: Path) -> SourcesClient:
    """One solved dispatch record, registered for HTTP calls.

    `_record_path_of` reads the same on-disk record `network_map_sources`/
    `network_source_values` can be called against directly, so a happy-path
    test can assert the HTTP body equals the service's own return value
    rather than re-deriving expectations by hand.
    """
    network_id = write_record_network(solved(_dispatch_network()), tmp_path)
    return SourcesClient(TestClient(app), network_id)


def test_the_sources_endpoint_returns_the_service_catalog(
    http_client: SourcesClient,
) -> None:
    expected = network_map_sources(_record_path_of(http_client.network_id))

    res = http_client.sources()

    assert res.status_code == 200, res.text
    assert res.json() == expected


def test_the_values_endpoint_returns_the_service_payload(
    http_client: SourcesClient,
) -> None:
    expected = network_source_values(
        _record_path_of(http_client.network_id),
        "Bus",
        "marginal_price",
        step=None,
        start=None,
        end=None,
    )

    res = http_client.values(component="Bus", source="marginal_price")

    assert res.status_code == 200, res.text
    assert res.json() == expected


def test_the_values_endpoint_passes_through_step_and_window(
    http_client: SourcesClient,
) -> None:
    start = pd.Timestamp("2024-01-01T00:00:00")
    end = pd.Timestamp("2024-01-01T01:00:00")
    expected = network_source_values(
        _record_path_of(http_client.network_id),
        "Link",
        "p0",
        step="snapshot",
        start=start,
        end=end,
    )

    res = http_client.values(
        component="Link",
        source="p0",
        step="snapshot",
        start=start.isoformat(),
        end=end.isoformat(),
    )

    assert res.status_code == 200, res.text
    assert res.json() == expected
    # The window actually took effect (one snapshot of two), not merely
    # accepted and ignored.
    assert expected["steps"] is not None
    assert expected["steps"]["start"] == [start.isoformat()]


def test_a_missing_record_is_a_404_on_sources(http_client: SourcesClient) -> None:
    with new_session() as db:
        row = db.get(Network, http_client.network_id)
        shutil.rmtree(row.record_path)

    res = http_client.sources()

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network record not found"


def test_a_missing_record_is_a_404_on_values(http_client: SourcesClient) -> None:
    with new_session() as db:
        row = db.get(Network, http_client.network_id)
        shutil.rmtree(row.record_path)

    res = http_client.values(component="Bus", source="p")

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network record not found"


def test_an_unknown_component_is_a_404_through_http(
    http_client: SourcesClient,
) -> None:
    res = http_client.values(component="Generator", source="p_nom")

    assert res.status_code == 404, res.text


def test_an_unknown_source_is_a_404_through_http(http_client: SourcesClient) -> None:
    res = http_client.values(component="Bus", source="nonesuch")

    assert res.status_code == 404, res.text
