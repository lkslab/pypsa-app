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

from typing import TYPE_CHECKING

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.services.map_sources import _static_entry, network_map_sources
from pypsa_app.backend.services.record import (
    ComponentNotFoundError,
    record_sql,
    write_network_record,
)
from tests.helpers.networks import solved

if TYPE_CHECKING:
    from pathlib import Path

# --- record-door section: manifest specs and static column schema ---------


def _catalog_network() -> pypsa.Network:
    """A small network exercising every source-spec shape the catalog needs.

    `Bus.country` is a custom column the pypsa registry has no entry for
    (mirroring `ac_dc_meshed`'s `Bus.country`): frame-only, absent from the
    manifest. `Generator.efficiency` is connection-scoped (`bus="connection"`
    in the registry, since it is a per-port attribute) and time-varying.
    `Generator.p_nom` is an ordinary static attribute; `Generator.p_max_pu`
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
