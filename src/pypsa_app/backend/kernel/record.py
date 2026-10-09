"""The app's only door to `datarecord`.

Networks are stored as datarecord parquet directories in the format PyPSA
itself owns (`Network.to_datarecord` / `Network.from_datarecord`). Converting an
uploaded source file into a record, opening a record for lazy per-attribute
reads, materialising a `pypsa.Network` back out of it and sizing it on disk all
go through here, so no other module imports `datarecord` (the
`only-record-imports-datarecord` import-linter contract) and the storage format
stays swappable from one file.

The SQL views over an opened record live in `kernel.record_views`.

Failures cross the door as `RecordError`, never as whatever pypsa, duckdb or
narwhals happened to raise underneath. Callers refuse a bad file on one
exception type instead of guessing at a library's exception tree. Their
messages are written for the user and name no path the app chose, since a
`ValueError` reaches the client verbatim (`utils.errors.sanitize_task_error`).
The underlying error stays chained, for the logs.

Each call opens its own in-memory DuckDB connection. Connections are cheap,
carry the record root they were opened against, and a shared one would need a
lock the read path does not otherwise want.
"""

from __future__ import annotations

import json
import tempfile
import threading
import warnings
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import duckdb
import pypsa
from datarecord import Record, connect, write_record
from pypsa.network.io.datarecord import (
    DatarecordExportError,
)

from pypsa_app.backend.errors import DomainError

if TYPE_CHECKING:
    from collections.abc import Iterator


# What `open_record` returns, for callers that hold one without importing
# datarecord themselves.
type OpenRecord = Record

# Ingest formats accepted anywhere in the app. Compared against a lowercased
# suffix, so matching stays case-insensitive.
SUPPORTED_SOURCE_SUFFIXES: frozenset[str] = frozenset({".nc", ".h5", ".xlsx"})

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

# Listed in error messages, so the user is told what the app does accept.
ACCEPTED_SOURCE_SUFFIXES = ", ".join(sorted(SUPPORTED_SOURCE_SUFFIXES))

# `.nc` and `.h5` sources are HDF5-backed and the local-mode task queue runs
# imports on a thread pool, and HDF5 is not thread-safe. Held only around the
# `pypsa.Network(source)` call below, reads of an already-written record are
# pure parquet and take no lock.
_source_load_lock = threading.Lock()


class RecordError(DomainError):
    """A network and a record could not be turned into one another."""

    status_code = 422


class SourceLoadError(RecordError):
    """An ingest source file could not be read as a network."""


class RecordWriteError(RecordError):
    """A network could not be converted into a record."""


class RecordBuildError(RecordError):
    """A record could not be materialised back into a network."""


class StaleRecordError(RecordError):
    """The record was written by an older record format and must be re-imported."""

    status_code = 409

    def __init__(self) -> None:
        super().__init__("the network was stored by an older app version; re-import it")


class CorruptRecordError(RecordError):
    """A stored record is malformed, so part of it cannot be read."""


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


class ComponentNotFoundError(DomainError):
    """The record holds no such component type."""

    status_code = 404


def load_source_network(
    path: Path, *, display_name: str | None = None
) -> tuple[pypsa.Network, dict[str, dict[str, str]]]:
    """Read an uploaded source file (`SUPPORTED_SOURCE_SUFFIXES`) as a network.

    Returns the network and the names pypsa rewrote on load to break a clash
    across component types, `{type: {old: new}}`, empty when nothing clashed.

    `display_name` is the name the user knows the file by, for the failure
    message when `path` is an internal temp name.
    """
    try:
        with _source_load_lock, _dispatchable(path) as source:
            n = pypsa.Network(str(source))
    except Exception as exc:
        msg = f"{display_name or path.name} could not be read as a network"
        raise SourceLoadError(msg) from exc
    return n, getattr(n, "deduplicated_names", {})


@contextmanager
def _dispatchable(path: Path) -> Iterator[Path]:
    """`path`, behind a lowercased suffix when its real one is uppercased.

    pypsa picks its reader by literal suffix, so `STUDY.NC` dispatches to
    nothing. Registered files are read in place and must not be renamed, so a
    symlink in a scratch directory lowers the suffix without touching the
    user's file.
    """
    suffix = path.suffix.lower()
    if path.suffix == suffix:
        yield path
        return
    with tempfile.TemporaryDirectory() as scratch:
        link = Path(scratch) / f"source{suffix}"
        link.symlink_to(path.resolve())
        yield link


# The fork's own "experimental format" warning, the only one worth silencing.
_EXPERIMENTAL = "The datarecord format is experimental"


def _quiet_experimental() -> None:
    """Inside a `catch_warnings` block, drop the fork's "experimental format" notice."""
    warnings.filterwarnings("ignore", message=_EXPERIMENTAL, category=UserWarning)


def write_network_record(n: pypsa.Network, dest: Path) -> None:
    """Persist `n` as a standalone record directory at `dest`.

    Atomicity is datarecord's own. It writes to a sibling `.staging/` directory
    and renames, so a failed write leaves no `dest`. An existing `dest` is a
    `FileExistsError` rather than an overwrite, which fresh UUID paths never hit.

    Networks PyPSA's exporter refuses (a dtype one attribute holds differently
    across types, a dangling carrier, a free-standing shape) fail here as a
    `RecordWriteError` carrying the exporter's own message.
    """
    try:
        with warnings.catch_warnings():
            _quiet_experimental()
            write_record(None, n.to_datarecord(), connect(), uri=str(dest))
    except DatarecordExportError as exc:
        raise RecordWriteError(str(exc)) from exc
    except Exception as exc:
        msg = "the network could not be converted into a record"
        raise RecordWriteError(msg) from exc


def open_record(path: Path) -> OpenRecord:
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
        _quiet_experimental()
        return Record.at(str(path), connect())


def build_network(path: Path) -> pypsa.Network:
    """Materialise the whole record at `path` as a `pypsa.Network`."""
    record = open_record(path)
    try:
        with warnings.catch_warnings():
            _quiet_experimental()
            return pypsa.Network.from_datarecord(record)
    except Exception as exc:
        msg = "the stored network could not be read"
        raise RecordBuildError(msg) from exc


def record_size(path: Path) -> int:
    """Bytes on disk of the record directory at `path`."""
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


# The member name is the table's index rather than a column of it.
NAME_COLUMN = "name"

# How a record files a row, not attributes of the component.
BOOKKEEPING_COLUMNS = frozenset({"scenario", "order_key"})
