"""The record door's manifest specs and static column schema.

`RecordReader.attribute_specs`/`static_columns` run directly against a record in a
temp directory, with no HTTP and no app/DB fixtures. A hand-built network is written
with `write_network_record`, as in `tests/helpers/networks.py`, but kept local since
nothing here needs a `Network` row.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from recordstats import (
    ComponentNotFoundError,
    open_record,
)

if TYPE_CHECKING:
    from pathlib import Path


# --- record-door section: manifest specs and static column schema ---------


def test_a_static_manifest_attribute_reports_unit_default_and_time_varying(
    record_path: Path,
) -> None:
    with open_record(record_path) as reader:
        specs = reader.attribute_specs("Generator")

    spec = specs["p_nom"]
    assert spec["dtype"] == "DOUBLE"
    assert spec["default"] == 0.0
    assert spec["unit"] == "MW"
    assert spec["time_varying"] is False
    assert spec["connection"] is False


def test_a_time_varying_manifest_attribute_is_flagged(record_path: Path) -> None:
    with open_record(record_path) as reader:
        specs = reader.attribute_specs("Generator")

    assert specs["p_max_pu"]["time_varying"] is True


def test_a_connection_scoped_attribute_is_flagged(record_path: Path) -> None:
    with open_record(record_path) as reader:
        specs = reader.attribute_specs("Generator")

    assert specs["efficiency"]["connection"] is True


def test_a_time_varying_attributes_dtype_is_what_the_long_view_serves(
    record_path: Path,
) -> None:
    """`efficiency` is varying and its registry declaration is VARCHAR-typed, but the
    long view casts `value` to DOUBLE, so `dtype` must be `"DOUBLE"` or a numeric-only
    catalog build would drop it.
    """
    with open_record(record_path) as reader:
        specs = reader.attribute_specs("Generator")

    assert specs["efficiency"]["dtype"] == "DOUBLE"


def test_a_custom_column_is_static_and_a_declared_attribute(
    record_path: Path,
) -> None:
    """The record format grants a custom column to its type like any other."""
    with open_record(record_path) as reader:
        columns = reader.static_columns("Bus")
        specs = reader.attribute_specs("Bus")

    assert columns["country"] == "VARCHAR"
    assert specs["country"]["dtype"] == "VARCHAR"
    assert specs["country"]["time_varying"] is False


def test_static_columns_excludes_bookkeeping_columns(record_path: Path) -> None:
    with open_record(record_path) as reader:
        columns = reader.static_columns("Bus")

    assert "name" not in columns
    assert "scenario" not in columns
    assert "order_key" not in columns
    assert columns["v_nom"] == "DOUBLE"


def test_an_undeclared_type_gives_an_empty_attribute_spec_mapping(
    record_path: Path,
) -> None:
    with open_record(record_path) as reader:
        assert reader.attribute_specs("StorageUnit") == {}


def test_an_undeclared_type_raises_from_static_columns(record_path: Path) -> None:
    with open_record(record_path) as reader, pytest.raises(ComponentNotFoundError):
        reader.static_columns("StorageUnit")
