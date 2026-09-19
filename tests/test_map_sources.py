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

from pypsa_app.backend.services.record import (
    ComponentNotFoundError,
    record_sql,
    write_network_record,
)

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
