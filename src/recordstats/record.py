"""Opening a stored network record for lazy reads.

Networks are stored as datarecord parquet directories in the format PyPSA
itself owns. This is the read side's only door to `datarecord`: it opens a
record and refuses a stale or malformed one as a `RecordReadError`, never as
whatever datarecord, duckdb or narwhals happened to raise underneath.

Each call opens its own in-memory DuckDB connection, so none is shared across threads.
"""

from __future__ import annotations

import json
import warnings
from contextlib import contextmanager
from typing import TYPE_CHECKING

import duckdb
import pypsa
from datarecord import Record, connect

from recordstats.errors import CorruptRecordError, StaleRecordError

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

# Columns of every long input/output frame a record holds, one row per
# attribute value that differs from its default.
LONG_COLUMNS = (
    "name",
    "bus",
    "snapshot",
    "period",
    "scenario",
    "attribute",
    "breakpoint",
    "value",
)

# The member name is the table's index rather than a column of it.
NAME_COLUMN = "name"

# How a record files a row, not attributes of the component.
BOOKKEEPING_COLUMNS = frozenset({"scenario", "order_key"})

# The fork's own "experimental format" warning, the only one worth silencing.
_EXPERIMENTAL = "The datarecord format is experimental"


@contextmanager
def corrupt(fact: str) -> Iterator[None]:
    """Translate a DuckDB failure on a malformed record into `CorruptRecordError`.

    `fact` names the record fact that could not be read; the DuckDB message
    stays on the cause chain, since it can carry file paths.
    """
    try:
        yield
    except duckdb.Error as exc:
        msg = f"the stored record is malformed: {fact} could not be read"
        raise CorruptRecordError(msg) from exc


def open_record(path: Path) -> Record:
    """The record at `path`. No file is scanned until a frame is looked up.

    Raises `StaleRecordError` for a record without PyPSA's `meta.pypsa`
    attributes. The raw manifest is read first, since an older one may not
    validate under the current schema.
    """
    manifest = path / "manifest.json"
    if manifest.is_file():
        try:
            meta = json.loads(manifest.read_text()).get("meta") or {}
        except (ValueError, AttributeError) as exc:
            msg = "the stored record is malformed: its manifest could not be read"
            raise CorruptRecordError(msg) from exc
        if "attributes" not in (meta.get("pypsa") or {}):
            raise StaleRecordError
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=_EXPERIMENTAL, category=UserWarning)
        return Record.at(str(path), connect())


def load_network(path: Path) -> pypsa.Network:
    """Materialise the whole record at `path` as a `pypsa.Network`."""
    record = open_record(path)
    try:
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore", message=_EXPERIMENTAL, category=UserWarning
            )
            return pypsa.Network.from_datarecord(record)
    except Exception as exc:
        msg = "the stored network could not be read"
        raise CorruptRecordError(msg) from exc
