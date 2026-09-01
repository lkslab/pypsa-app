"""The app's only door to `datarecord`.

Networks are stored as datarecord parquet directories. Everything the rest of
the app does with one — converting an uploaded source file into a record,
opening a record for lazy per-attribute reads, materialising a `pypsa.Network`
back out of it, sizing it on disk — goes through here, so no other module
imports `datarecord` and the storage format stays swappable from one file.

Failures cross the door as `RecordError`, never as whatever pypsa, duckdb or
narwhals happened to raise underneath: callers refuse a bad file on one
exception type instead of guessing at a library's exception tree. Their
messages are written for the user and name no path the app chose, since a
`ValueError` reaches the client verbatim (`utils.errors.sanitize_task_error`);
the underlying error stays chained, for the logs.

Each call opens its own in-memory DuckDB connection: connections are cheap,
carry the record root they were opened against, and a shared one would need a
lock the read path does not otherwise want.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

import narwhals as nw
import pypsa
from datarecord import DirectoryRecord, LazyFrames, connect, write_record
from datarecord.tools.pypsa import PyPSA

if TYPE_CHECKING:
    from pathlib import Path

    from datarecord import Flags, Frames, Schema
    from duckdb import DuckDBPyConnection

# Ingest formats accepted anywhere in the app. Compared against a lowercased
# suffix, so matching stays case-insensitive.
SUPPORTED_SOURCE_SUFFIXES: frozenset[str] = frozenset({".nc", ".h5", ".xlsx"})

# `.nc` and `.h5` sources are HDF5-backed and the local-mode task queue runs
# imports on a thread pool; HDF5 is not thread-safe. Held only around the
# `pypsa.Network(source)` call below — reads of an already-written record are
# pure parquet and take no lock.
_source_load_lock = threading.Lock()


class RecordError(ValueError):
    """A network and a record could not be turned into one another.

    A `ValueError`, because that is what the routes and the CLI already treat
    as "the file you handed us is not usable" rather than as a server fault.
    """


class SourceLoadError(RecordError):
    """An ingest source file could not be read as a network."""


class RecordWriteError(RecordError):
    """A network could not be converted into a record."""


class RecordBuildError(RecordError):
    """A record could not be materialised back into a network."""


def load_source_network(path: Path) -> pypsa.Network:
    """Read an uploaded source file (`SUPPORTED_SOURCE_SUFFIXES`) as a network."""
    try:
        with _source_load_lock:
            return pypsa.Network(str(path))
    except Exception as exc:
        msg = f"{path.name} could not be read as a network"
        raise SourceLoadError(msg) from exc


def write_network_record(n: pypsa.Network, dest: Path) -> None:
    """Persist `n` as a standalone record directory at `dest`.

    Atomicity is datarecord's own: it writes to a sibling `.staging/` directory
    and renames, so a failed write leaves no `dest`. An existing `dest` is a
    `FileExistsError` rather than an overwrite, which fresh UUID paths never hit.

    Networks datarecord cannot represent — one still carrying pypsa's `"now"`
    placeholder snapshot is the common case — fail here, as a `RecordWriteError`.
    """
    try:
        write_record(None, PyPSA.to_datarecord(n), connect(), uri=str(dest))
    except Exception as exc:
        msg = "the network could not be converted into a record"
        raise RecordWriteError(msg) from exc


def open_record(path: Path) -> DirectoryRecord:
    """The record at `path`; no file is scanned until a frame is looked up."""
    return DirectoryRecord(str(path), connect())


def build_network(path: Path) -> pypsa.Network:
    """Materialise the whole record at `path` as a `pypsa.Network`."""
    try:
        return cast("pypsa.Network", PyPSA.build(_OrderedRecord(open_record(path))))
    except Exception as exc:
        msg = "the stored network could not be read"
        raise RecordBuildError(msg) from exc


def record_size(path: Path) -> int:
    """Bytes on disk of the record directory at `path`."""
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


@dataclass(frozen=True)
class _OrderedRecord:
    """A `DirectoryRecord` whose member frames carry an `order_key` column.

    Works around a gap in datarecord at the pinned commit: the PyPSA tool
    restores member order with `ORDER BY order_key`, but only the layered read
    path emits that column — a standalone directory's order is its file order,
    so `PyPSA.build(DirectoryRecord(...))` fails to bind the column. Numbering
    the rows as they come out of the parquet file reproduces exactly the order
    the tool is asking for. Drop this once datarecord builds from a directory.

    Only `build_network` needs it; `open_record` hands out the plain record so
    reads see the columns the files actually hold.
    """

    inner: DirectoryRecord

    # The PyPSA tool reaches for the backing connection to run its own SQL.
    @property
    def con(self) -> DuckDBPyConnection:
        return cast("DuckDBPyConnection", self.inner.con)

    @property
    def schema(self) -> Schema:
        return self.inner.schema

    @property
    def dims(self) -> Frames:
        return self.inner.dims

    @property
    def components(self) -> Frames:
        return _numbered(self.inner.components)

    @property
    def connections(self) -> Frames:
        return _numbered(self.inner.connections)

    @property
    def attributes(self) -> Frames:
        return self.inner.attributes

    @property
    def outputs(self) -> Frames:
        return self.inner.outputs

    def flags(self, ctype: str) -> dict[str, Flags]:
        return cast("dict[str, Flags]", self.inner.flags(ctype))


def _numbered(frames: Frames) -> LazyFrames:
    """`frames` with a row-position `order_key`, still built only on lookup."""

    def build(key: str) -> nw.LazyFrame[Any]:
        relation = frames[key].to_native()
        return cast(
            "nw.LazyFrame[Any]",
            nw.from_native(relation.project("*, row_number() OVER () AS order_key")),
        )

    return LazyFrames(tuple(frames), build)
