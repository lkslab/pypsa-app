"""The app's only door to `datarecord`.

Networks are stored as datarecord parquet directories. Everything the rest of
the app does with one — converting an uploaded source file into a record,
opening a record for lazy per-attribute reads, reading one page of a component
table out of it, materialising a `pypsa.Network` back out of it, sizing it on
disk — goes through here, so no other module imports `datarecord` and the
storage format stays swappable from one file.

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

import operator
import threading
from dataclasses import dataclass
from functools import reduce
from typing import TYPE_CHECKING, Any, Literal, TypedDict, cast

import narwhals as nw
import pypsa
from datarecord import DirectoryRecord, LazyFrames, connect, write_record
from datarecord.tools.pypsa import PyPSA

from pypsa_app.backend.utils.serializers import is_nonfinite_float

if TYPE_CHECKING:
    from pathlib import Path

    from datarecord import Flags, Frames, Schema
    from duckdb import DuckDBPyConnection, DuckDBPyRelation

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


class ComponentPage(TypedDict):
    """One page of a component's static table, as ComponentDataResponse expects."""

    component: str
    columns: list[str]
    dtypes: dict[str, str]
    index: list[str]
    data: list[list[Any]]
    total: int
    offset: int
    limit: int


# The member name is the table's index rather than a column of it.
_NAME_COLUMN = "name"

# How a record files a row, not attributes of the component: the type the file
# is already named after, the tombstone flag, the scenario axis.
_BOOKKEEPING_COLUMNS = frozenset({"component_type", "deleted", "scenario"})

# The table client switches on `bool` and on an `int`/`float` prefix, so the
# dtype strings stay pandas' spelling rather than narwhals'.
_DTYPE_NAMES = {
    "Boolean": "bool",
    "String": "object",
    "Categorical": "object",
    "Enum": "object",
    "Date": "datetime64[ns]",
    "Datetime": "datetime64[ns]",
    "Duration": "timedelta64[ns]",
}


def component_page(  # noqa: PLR0913
    record_path: Path,
    component: str,
    *,
    offset: int,
    limit: int,
    sort_by: str | None = None,
    sort_dir: Literal["asc", "desc"] = "asc",
    search: str | None = None,
    name_eq: str | None = None,
) -> ComponentPage:
    """One page of `component`'s static table, read out of the record at `record_path`.

    Filtering, sorting and the slice are all pushed into the frame, so the only
    rows that leave the parquet files are the page itself plus the count behind
    `total` — a component table never loads the network.

    Static means non-varying: an attribute that varies over a snapshot lives in
    the record's long frames and is no column here.

    Raises `KeyError` for a component type the record does not hold; the route
    maps that to a 404.
    """
    frame = _component_frame(open_record(record_path), component)
    schema = frame.collect_schema()
    columns = [
        name
        for name in schema.names()
        if name != _NAME_COLUMN and name not in _BOOKKEEPING_COLUMNS
    ]
    frame = frame.select(_NAME_COLUMN, *columns)

    if name_eq is not None:
        frame = frame.filter(nw.col(_NAME_COLUMN) == name_eq)
    if search:
        frame = frame.filter(_search_expr([_NAME_COLUMN, *columns], search))

    total = int(frame.select(nw.len()).collect().rows()[0][0])

    if sort_by and (sort_by == _NAME_COLUMN or sort_by in columns):
        frame = frame.sort(sort_by, descending=sort_dir == "desc")

    rows = _sliced(frame, offset, limit).collect().rows()
    return {
        "component": component,
        "columns": columns,
        "dtypes": {name: _dtype_name(schema[name]) for name in columns},
        "index": [str(row[0]) for row in rows],
        "data": [
            [None if is_nonfinite_float(value) else value for value in row[1:]]
            for row in rows
        ],
        "total": total,
        "offset": offset,
        "limit": limit,
    }


def _component_frame(record: DirectoryRecord, component: str) -> nw.LazyFrame[Any]:
    """The wide frame `component`'s members are in, node types before branch ones.

    datarecord keeps the two apart, and which one a pypsa type lands in is its
    business, not the caller's — asking for `Line` should not depend on knowing
    it is a connection.
    """
    frames = record.components if component in record.components else record.connections
    return cast("nw.LazyFrame[Any]", frames[component])


def _search_expr(columns: list[str], search: str) -> nw.Expr:
    """Case-insensitive substring match on any of `columns`, read as text.

    Non-regex, so a user typing `[` searches for a bracket. A null column reads
    as no match rather than as a null that would drop the row.
    """
    needle = search.lower()
    return reduce(
        operator.or_,
        (
            nw.col(name)
            .cast(nw.String)
            .str.to_lowercase()
            .str.contains(needle, literal=True)
            .fill_null(value=False)
            for name in columns
        ),
    )


def _sliced(frame: nw.LazyFrame[Any], offset: int, limit: int) -> nw.LazyFrame[Any]:
    """`frame` narrowed to the `offset`/`limit` window, still unexecuted.

    narwhals' lazy API has `head` but no offset, and taking `offset + limit`
    rows to throw the first `offset` away reads the whole table on a deep page.
    Every frame a record hands over is DuckDB-backed, so its own LIMIT is there.
    """
    relation = cast("DuckDBPyRelation", frame.to_native())
    return cast(
        "nw.LazyFrame[Any]", nw.from_native(relation.limit(limit, offset=offset))
    )


def _dtype_name(dtype: object) -> str:
    """A frame dtype as the pandas-style string the table client reads.

    Parameterised dtypes (`Datetime(time_unit='us', ...)`) drop their parameters.
    """
    base = str(dtype).split("(")[0]
    return _DTYPE_NAMES.get(base, base.lower())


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
