"""The app's only door to `datarecord`.

Networks are stored as datarecord parquet directories. Converting an uploaded
source file into a record, opening a record for lazy per-attribute reads,
reading one page of a component table out of it, materialising a
`pypsa.Network` back out of it, sizing it on disk, all of it goes through
here, so no other module imports `datarecord` and the storage format stays
swappable from one file.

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

import logging
import operator
import tempfile
import threading
from contextlib import contextmanager
from functools import reduce
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypedDict, cast

import narwhals as nw
import numpy as np
import pandas as pd
import pypsa
from datarecord import DirectoryRecord, connect, write_record
from datarecord.tools.base import UnsupportedRecordError
from datarecord.tools.pypsa import PyPSA

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.utils.serializers import is_nonfinite_float

if TYPE_CHECKING:
    from collections.abc import Iterator

    from datarecord.record import LazyFrames
    from duckdb import DuckDBPyConnection, DuckDBPyRelation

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

logger = logging.getLogger(__name__)


class RecordError(DomainError):
    """A network and a record could not be turned into one another."""

    status_code = 422


class SourceLoadError(RecordError):
    """An ingest source file could not be read as a network."""


class RecordWriteError(RecordError):
    """A network could not be converted into a record."""


class RecordBuildError(RecordError):
    """A record could not be materialised back into a network."""


class ComponentNotFoundError(DomainError):
    """The record holds no such component type."""

    status_code = 404


def load_source_network(
    path: Path, *, display_name: str | None = None
) -> pypsa.Network:
    """Read an uploaded source file (`SUPPORTED_SOURCE_SUFFIXES`) as a network.

    `display_name` is the name the user knows the file by, for the failure
    message when `path` is an internal temp name.
    """
    try:
        with _source_load_lock, _dispatchable(path) as source:
            return pypsa.Network(str(source))
    except Exception as exc:
        msg = f"{display_name or path.name} could not be read as a network"
        raise SourceLoadError(msg) from exc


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


def write_network_record(n: pypsa.Network, dest: Path) -> None:
    """Persist `n` as a standalone record directory at `dest`.

    Atomicity is datarecord's own. It writes to a sibling `.staging/` directory
    and renames, so a failed write leaves no `dest`. An existing `dest` is a
    `FileExistsError` rather than an overwrite, which fresh UUID paths never hit.

    A name claimed by more than one component type, which pypsa allows and a
    record does not, is resolved first by `dedupe_component_names`, in place on
    `n`, so the record the app keeps and whatever the caller goes on to read
    off `n` agree. What datarecord still cannot represent fails here as a
    `RecordWriteError` whose detail says why, since the user picked the file
    and can act only on the reason.
    """
    renamed = dedupe_component_names(n)
    if renamed:
        logger.info(
            "Renamed components whose name another type also used",
            extra={"renamed": renamed, "record": str(dest)},
        )
    try:
        write_record(None, PyPSA.to_datarecord(n), connect(), uri=str(dest))
    except UnsupportedRecordError as exc:
        clashing = frozenset(exc.missing.names)
        msg = (
            _name_clash_detail(n, clashing)
            if clashing
            else f"the network cannot be stored as a record: {exc.missing.describe()}"
        )
        raise RecordWriteError(msg) from exc
    except Exception as exc:
        msg = "the network could not be converted into a record"
        raise RecordWriteError(msg) from exc


def dedupe_component_names(n: pypsa.Network) -> int:
    """Give every member of `n` a name unique across component types, in place.

    pypsa scopes names per type and a record keys them record-wide. pypsa-eur
    names each load and store after its bus, so nearly every one of its
    networks clashes. Buses keep their names, since everything else points at
    them through `bus`, `bus0`, `bus1`; a clashing member of any other type
    becomes ``<name> [<Type>]``. A renamed carrier is followed by every
    `carrier` attribute that named it. Returns how many members were renamed.
    """
    claimed: dict[str, str] = {}
    clashing: set[str] = set()
    for c in _record_components(n):
        for name in _member_names(c.static.index):
            if claimed.setdefault(name, c.name) != c.name:
                clashing.add(name)
    if not clashing:
        return 0

    renamed = 0
    for c in _record_components(n):
        if c.name == "Bus":
            continue
        mapping = {
            value: f"{value} [{c.name}]"
            for value in _member_values(c.static.index)
            if str(value) in clashing
        }
        if not mapping:
            continue
        _rename_members(c, mapping)
        if c.name == "Carrier":
            _follow_carrier_renames(n, mapping)
        renamed += len(mapping)
    return renamed


def _record_components(n: pypsa.Network) -> Iterator[Any]:
    """The component types a record would hold: non-empty, not standard types.

    Mirrors what datarecord exports, so a clash only it would see is caught
    here and a type it never writes is left alone.
    """
    return (
        c
        for c in n.components
        if not c.static.empty and c.name not in n.standard_type_components
    )


def _member_values(index: pd.Index) -> pd.Index:
    """The `name` level of a member index, the whole index when it has one level."""
    if isinstance(index, pd.MultiIndex) and "name" in (index.names or []):
        return index.get_level_values("name")
    return index


def _member_names(index: pd.Index) -> list[str]:
    return [str(value) for value in _member_values(index)]


def _rename_members(c: Any, mapping: dict[Any, str]) -> None:
    """Rename `c`'s members in its static frame and every dynamic frame.

    The frames are pypsa's own, so replacing their axes is the rename.
    """
    c.static.index = _renamed(c.static.index, mapping)
    for frame in c.dynamic.values():
        if not frame.empty:
            frame.columns = _renamed(frame.columns, mapping)


def _renamed(index: pd.Index, mapping: dict[Any, str]) -> pd.Index:
    """`index` with `mapping` applied to its `name` level, or to all of it."""
    names = list(index.names or [])
    if isinstance(index, pd.MultiIndex) and "name" in names:
        at = names.index("name")
        return pd.MultiIndex.from_tuples(
            [
                tuple(mapping.get(v, v) if i == at else v for i, v in enumerate(key))
                for key in index
            ],
            names=names,
        )
    return pd.Index([mapping.get(v, v) for v in index], name=index.name)


def _follow_carrier_renames(n: pypsa.Network, mapping: dict[Any, str]) -> None:
    """Point every `carrier` attribute at the renamed carrier."""
    for c in n.components:
        if c.name != "Carrier" and "carrier" in c.static.columns:
            c.static["carrier"] = c.static["carrier"].replace(mapping)


def _name_clash_detail(n: pypsa.Network, clashing: frozenset[str]) -> str:
    """Why a record refuses `n`: which types share names, and a few of them.

    datarecord reports the names alone. A sector-coupled network reuses every
    bus name for its loads, links and stores, so the list runs to thousands;
    the count, the types involved and three examples say the same in a line.
    """
    types: list[str] = []
    examples: list[str] = []
    for c in n.components:
        hits = [str(name) for name in c.static.index if str(name) in clashing]
        if not hits:
            continue
        types.append(c.name)
        # Buses come first, so the examples read as the network's own names
        # rather than the numbered lines a sorted list would lead with.
        examples.extend(hits[: 3 - len(examples)])
    shown = ", ".join(repr(name) for name in examples)
    return (
        f"{len(clashing)} names are used by more than one component type "
        f"({', '.join(sorted(types))}), for example {shown}; a record needs every "
        "name unique across types"
    )


def open_record(path: Path) -> DirectoryRecord:
    """The record at `path`. No file is scanned until a frame is looked up."""
    return DirectoryRecord(str(path), connect())


# A record holding any of these output frames has been solved: pypsa's own
# `objective` never survives the round trip (read-only, so datarecord skips
# it), the optimised capacities and flows do.
RESULT_OUTPUTS: frozenset[str] = frozenset(
    {"p_nom_opt", "s_nom_opt", "e_nom_opt", "p", "p0"}
)


def has_results(path: Path) -> bool:
    """Whether the record at `path` holds optimisation results.

    Lists the record's output frames without scanning one, a directory open.
    """
    record = open_record(path)
    try:
        return bool(set(record.outputs) & RESULT_OUTPUTS)
    finally:
        record.con.close()


def build_network(path: Path) -> pypsa.Network:
    """Materialise the whole record at `path` as a solved `pypsa.Network`.

    datarecord's `build` reconstructs the model's inputs alone; a record's
    `outputs/` frames are read back onto it here, so a caller reading
    `n.statistics` sees the dispatch and the optimised capacities the record
    holds rather than an unsolved network with the right snapshots. pypsa's
    `objective` never survives the round trip (read-only, so datarecord skips
    it), which is why `has_results` reads the record and not the network.
    """
    record = open_record(path)
    try:
        n = cast("pypsa.Network", PyPSA.build(record))
        _attach_results(n, record)
    except Exception as exc:
        msg = "the stored network could not be read"
        raise RecordBuildError(msg) from exc
    finally:
        record.con.close()
    return n


def _attach_results(n: pypsa.Network, record: DirectoryRecord) -> None:
    """Read every output frame of `record` back onto `n`, in place.

    A long output frame keys its rows by member name alone (a record keeps
    names unique across types), so each row is matched to its component type
    and static position through the network's own member table, in DuckDB,
    and comes out as numbers only: the pivot is a numpy scatter, never a
    per-row Python object. Rows on the snapshot axis become that type's
    dynamic frame for the attribute, rows without a snapshot its static
    column. A null `scenario` or `period` is the broadcast rule: the row
    holds for every scenario of that member, or every period.
    """
    members = _member_table(n)
    if members.empty:
        return
    con = record.con
    con.register(_MEMBERS_VIEW, members)
    con.register(_SNAPSHOTS_VIEW, _snapshot_table(n))
    try:
        for attribute in record.outputs:
            rows = (
                cast("DuckDBPyRelation", record.outputs[attribute].to_native())
                .set_alias("o")
                .join(con.table(_MEMBERS_VIEW).set_alias("m"), _MEMBER_MATCH)
                # A join result carries a generated alias, so the columns the
                # two attach steps read are named again here.
                .project("m.code, m.pos, o.snapshot, o.period, o.value")
                .set_alias("o")
            )
            _attach_series(n, attribute, rows.filter("o.snapshot IS NOT NULL"), con)
            _attach_static(n, attribute, rows.filter("o.snapshot IS NULL"))
    finally:
        con.unregister(_MEMBERS_VIEW)
        con.unregister(_SNAPSHOTS_VIEW)


# The member and snapshot tables' names on the record's connection, while
# results attach, and how an output row finds its member: by name, and by
# scenario where the row names one (a null scenario holds for every one).
_MEMBERS_VIEW = "_pypsa_app_members"
_SNAPSHOTS_VIEW = "_pypsa_app_snapshots"
_MEMBER_MATCH = "o.name = m.name AND (o.scenario IS NULL OR o.scenario = m.scenario)"


def _member_table(n: pypsa.Network) -> pd.DataFrame:
    """Every member of `n`: `name`, `scenario`, its type's `code` and static `pos`.

    `scenario` is null on a deterministic network, so the join above reduces
    to the name. The type is a number so a row fetch stays numeric.
    """
    frames = []
    for code, c in enumerate(n.components):
        if c.static.empty:
            continue
        index = c.static.index
        frames.append(
            pd.DataFrame(
                {
                    "name": _member_values(index).astype(str),
                    "scenario": (
                        index.get_level_values("scenario").astype(str)
                        if isinstance(index, pd.MultiIndex)
                        else None
                    ),
                    "code": code,
                    "pos": range(len(index)),
                }
            )
        )
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _snapshot_table(n: pypsa.Network) -> pd.DataFrame:
    """`n.snapshots` with each one's row position `at`, `period` too on a
    multi-period network, so a series row finds its row in the join."""
    snapshots = n.snapshots
    if isinstance(snapshots, pd.MultiIndex):
        return pd.DataFrame(
            {
                "period": snapshots.get_level_values(0),
                "snapshot": snapshots.get_level_values(1),
                "at": range(len(snapshots)),
            }
        )
    return pd.DataFrame({"snapshot": snapshots, "at": range(len(snapshots))})


def _attach_series(
    n: pypsa.Network, attribute: str, rows: DuckDBPyRelation, con: DuckDBPyConnection
) -> None:
    """Pivot the on-axis `rows` of `attribute` into each type's dynamic frame.

    A cell the rows do not cover takes the attribute's default, and a member
    no row names is left out of the frame, so pypsa reads it as static.
    """
    snapshots = n.snapshots
    on_axis = "o.snapshot = s.snapshot"
    if isinstance(snapshots, pd.MultiIndex):
        on_axis += " AND (o.period IS NULL OR o.period = s.period)"
    arrays = (
        rows.join(con.table(_SNAPSHOTS_VIEW).set_alias("s"), on_axis, how="left")
        .project("o.code, o.pos, s.at, o.value")
        .fetchnumpy()
    )
    codes = _column(arrays, "code").astype(np.intp)
    if not len(codes):
        return
    if np.ma.isMaskedArray(arrays["at"]) and arrays["at"].mask.any():
        msg = f"output '{attribute}' names snapshots the network does not have"
        raise ValueError(msg)
    at_snapshot = _column(arrays, "at").astype(np.intp)
    pos = _column(arrays, "pos").astype(np.intp)
    values = _column(arrays, "value")
    components = list(n.components)
    # Row counts run to tens of millions, so the type and member sets come
    # from counting sorts, never from `np.unique` (a full sort each).
    for code in np.flatnonzero(np.bincount(codes)):
        c = components[code]
        of_type = codes == code
        positions = np.flatnonzero(np.bincount(pos[of_type], minlength=len(c.static)))
        column_of = np.empty(len(c.static), dtype=np.intp)
        column_of[positions] = np.arange(len(positions))
        default = _default(c, attribute)
        wide = np.full(
            (len(snapshots), len(positions)),
            default,
            dtype=object if isinstance(default, str) else None,
        )
        wide[at_snapshot[of_type], column_of[pos[of_type]]] = values[of_type]
        c.dynamic[attribute] = pd.DataFrame(
            wide, index=snapshots, columns=c.static.index[positions]
        )


def _attach_static(n: pypsa.Network, attribute: str, rows: DuckDBPyRelation) -> None:
    """Set the static `attribute` of the members the off-axis `rows` name."""
    frame = rows.project("code, pos, value").df()
    components = list(n.components)
    for code, part in frame.groupby("code", sort=False):
        c = components[int(code)]
        if attribute not in c.static.columns:
            c.static[attribute] = _default(c, attribute)
        c.static.loc[c.static.index[part["pos"].to_numpy()], attribute] = part[
            "value"
        ].to_numpy()


def _column(arrays: dict[str, Any], key: str) -> Any:
    """`arrays[key]` as a plain array, a masked one filled with NaN."""
    column = arrays[key]
    return np.ma.filled(column, np.nan) if np.ma.isMaskedArray(column) else column


def _default(c: Any, attribute: str) -> Any:
    """pypsa's default for `attribute`, NaN for one its registry lacks."""
    if attribute in c.defaults.index:
        return c.defaults.loc[attribute, "default"]
    return float("nan")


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

# How a record files a row, not attributes of the component.
_BOOKKEEPING_COLUMNS = frozenset({"scenario", "order_key"})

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
    `total`. A component table never loads the network.

    Static means non-varying, an attribute that varies over a snapshot lives in
    the record's long frames and is no column here.

    Raises `ComponentNotFoundError` for a component type the record does not hold.
    """
    try:
        frame = _component_frame(open_record(record_path), component)
    except KeyError:
        msg = f"Component '{component}' not found"
        raise ComponentNotFoundError(msg) from None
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


def static_table(record_path: Path, component: str) -> pd.DataFrame | None:
    """`component`'s static frame, read straight out of the record at `record_path`.

    `name` is a column, not an index. `None` when the record holds no such
    component, rather than a `KeyError`, so a caller checking several
    component types in a row does not need one `try` per type.
    """
    try:
        frame = _component_frame(open_record(record_path), component)
    except KeyError:
        return None
    return cast("pd.DataFrame", frame.collect().to_pandas())


def connection_table(record_path: Path, component: str) -> pd.DataFrame | None:
    """`component`'s connection rows, with `name`, `bus`, `role` and `order_key`.

    One row per port a member has, `role` is `"input"`/`"output"` for a
    two-ended type and `"attached"` for a one-ported one, `order_key` is the
    port order pypsa wrote them in. `None` when the record holds no such
    component.
    """
    record = open_record(record_path)
    if component not in record.connections:
        return None
    frame = cast("nw.LazyFrame[Any]", record.connections[component])
    names = frame.collect_schema().names()
    columns = [c for c in ("name", "bus", "role", "order_key") if c in names]
    return cast("pd.DataFrame", frame.select(*columns).collect().to_pandas())


def _component_frame(record: DirectoryRecord, component: str) -> nw.LazyFrame[Any]:
    """The wide frame `component`'s members are in, node types before branch ones.

    datarecord keeps the two apart, and which one a pypsa type lands in is its
    business, not the caller's, asking for `Line` should not depend on knowing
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


class SourceSpec(TypedDict):
    """One manifest-declared input attribute, in record.py's own vocabulary.

    `datarecord.AttributeSpec` never leaves this module, a caller building a
    source catalog gets this instead.

    `dtype` is the DuckDB type the record door actually serves for the
    attribute - `"DOUBLE"` for a varying one, since `attribute()`'s long view
    always casts `value` to DOUBLE regardless of what the manifest declares.
    `time_varying` is whether the manifest declares any dims for the
    attribute (a long input row rather than a wide static column).
    `connection` is whether it is scoped to a component's connection (a port)
    rather than the component itself, e.g. a `Link`'s per-port `efficiency`.
    Non-finite defaults (`inf` capacity bounds) pass through as-is, cleaning
    one for a response is the caller's job.
    """

    dtype: str
    default: Any
    unit: str | None
    time_varying: bool
    connection: bool


class RecordSQL:
    """Named DuckDB views over one record, for callers that write their own SQL.

    Every view lives on the record's own connection and is created at most
    once per instance, the first time it is asked for. A caller that wants a
    frame reader instead of raw SQL should use one of the functions above.
    """

    def __init__(self, record: DirectoryRecord) -> None:
        self._record = record
        self.con = record.con
        self.components = frozenset(record.components)
        self.connections = frozenset(record.connections)
        self.outputs = frozenset(record.outputs)
        self.snapshot_count = _snapshot_count(record)
        self._views: set[str] = set()

    def static(self, component: str) -> str:
        """The `static_<component>` view name, the component's whole static frame.

        Raises `ComponentNotFoundError` when the record holds no such component.
        """
        return self._member_view("static", component, self._record.components)

    def attribute_specs(self, component: str) -> dict[str, SourceSpec]:
        """The manifest's declared input-attribute specs for `component`.

        `{}` for a type the manifest does not declare - an absent
        declaration, not an error, since a source catalog build asks every
        component type in turn.

        A varying attribute's `dtype` is `"DOUBLE"` regardless of what the
        manifest declares, since `attribute()`'s long view always casts
        `value` to DOUBLE (PyPSA's registry declares some varying attributes,
        e.g. `efficiency`, as `"static or series"`, which reaches the
        manifest as VARCHAR even though the long view never serves a string).
        """
        return {
            attribute: {
                "dtype": "DOUBLE" if spec.varying else spec.dtype,
                "default": spec.default,
                "unit": spec.unit,
                "time_varying": spec.varying,
                "connection": spec.bus == "connection",
            }
            for attribute, spec in self._record.schema.attributes.get(
                component, {}
            ).items()
        }

    def static_columns(self, component: str) -> dict[str, str]:
        """`component`'s static frame, column name to DuckDB type.

        Bookkeeping columns (`name`, `scenario`, `order_key`) are how a
        record files a row, not attributes of the component, and are
        excluded. Raises `ComponentNotFoundError` like `static()`.
        """
        view = self.static(component)
        relation = cast("DuckDBPyRelation", self._record.con.table(view))
        return {
            name: str(dtype)
            for name, dtype in zip(relation.columns, relation.types, strict=True)
            if name != _NAME_COLUMN and name not in _BOOKKEEPING_COLUMNS
        }

    def connections_of(self, component: str) -> str:
        """The `conn_<component>` view name, the component's connection rows.

        Raises `ComponentNotFoundError` when the record holds no such component.
        """
        return self._member_view("conn", component, self._record.connections)

    def output(self, attribute: str) -> str:
        """The `output_<attribute>` view name, `LONG_COLUMNS` with `value` as DOUBLE.

        Zero rows when the record holds no such output attribute, rather than
        an error, since an absent output means every value is 0.
        """
        return self._long_view("output", attribute, self._record.outputs)

    def attribute(self, attribute: str) -> str:
        """The `input_<attribute>` view name, `LONG_COLUMNS` with `value` as DOUBLE.

        Zero rows when the record holds no such input attribute.
        """
        return self._long_view("input", attribute, self._record.attributes)

    def query(self, sql: str, params: dict[str, object] | None = None) -> pd.DataFrame:
        """Run `sql` against the record's connection, its views included."""
        try:
            return cast(
                "pd.DataFrame", self._record.con.execute(sql, params or {}).fetchdf()
            )
        except Exception as exc:
            msg = "the record could not be queried"
            raise RecordError(msg) from exc

    @property
    def snapshot_axis(self) -> str:
        """The `dim_snapshot` view name, the record's whole snapshot axis.

        One column, `snapshot`. Created lazily like the others.
        """
        view = "dim_snapshot"
        if view not in self._views:
            relation = cast(
                "DuckDBPyRelation", self._record.dims["snapshot"].to_native()
            )
            relation.project("snapshot").create_view(view)
            self._views.add(view)
        return view

    @property
    def snapshot_is_timestamp(self) -> bool:
        """Whether the snapshot axis' DuckDB column type is a TIMESTAMP variant."""
        relation = cast("DuckDBPyRelation", self._record.dims["snapshot"].to_native())
        dtype = str(relation.types[relation.columns.index("snapshot")])
        return dtype.upper().startswith("TIMESTAMP")

    def materialize_views(self) -> list[str]:
        """Create every view this record can serve, and return their names sorted.

        Static and connection views for every component type, `output_<a>`
        for every attribute the record holds results for, `input_<a>` for
        every attribute any component's manifest declares as time-varying,
        and the snapshot axis - all up front, so a caller writing its own SQL
        (or a DuckDB error naming an unknown view) sees the whole schema
        rather than only the views an earlier lookup happened to create.
        """
        for component in self.components:
            self.static(component)
        for component in self.connections:
            self.connections_of(component)
        for name in self.outputs:
            self.output(name)
        varying = {
            attribute
            for component in self.components | self.connections
            for attribute, spec in self.attribute_specs(component).items()
            if spec["time_varying"]
        }
        for attribute in varying:
            self.attribute(attribute)
        _ = self.snapshot_axis
        return sorted(self._views)

    def _member_view(self, prefix: str, component: str, frames: LazyFrames) -> str:
        view = f"{prefix}_{component}"
        if component not in frames:
            msg = f"Component '{component}' not found"
            raise ComponentNotFoundError(msg)
        if view not in self._views:
            relation = cast("DuckDBPyRelation", frames[component].to_native())
            relation.create_view(view)
            self._views.add(view)
        return view

    def _long_view(self, prefix: str, attribute: str, frames: LazyFrames) -> str:
        if not attribute.isidentifier():
            msg = f"Attribute '{attribute}' is not a valid view name"
            raise RecordError(msg)
        view = f"{prefix}_{attribute}"
        if view in self._views:
            return view
        if attribute in frames:
            relation = cast("DuckDBPyRelation", frames[attribute].to_native())
            projection = ", ".join(
                "CAST(value AS DOUBLE) AS value" if c == "value" else c
                for c in LONG_COLUMNS
            )
            relation.project(projection).create_view(view)
        else:
            projection = ", ".join(
                "CAST(NULL AS DOUBLE) AS value"
                if c == "value"
                else f"CAST(NULL AS VARCHAR) AS {c}"
                for c in LONG_COLUMNS
            )
            self._record.con.execute(
                f"CREATE OR REPLACE VIEW {view} AS SELECT {projection} WHERE FALSE"
            )
        self._views.add(view)
        return view


def _snapshot_count(record: DirectoryRecord) -> int:
    """The record's snapshot count, from its own `snapshot` dim axis.

    datarecord always declares the `snapshot` dim for any record this app
    writes, so a record missing it raises rather than silently reading back a
    wrong count from some other frame.
    """
    relation = cast("DuckDBPyRelation", record.dims["snapshot"].to_native())
    row = relation.aggregate("count(*) AS n").fetchone()
    return int(row[0]) if row else 0


@contextmanager
def record_sql(record_path: Path) -> Iterator[RecordSQL]:
    """A `RecordSQL` door onto the record at `record_path`.

    A context manager so the views' lifetime is scoped to the block, even
    though closing the record's own in-memory connection would drop them
    anyway.
    """
    record = open_record(record_path)
    try:
        yield RecordSQL(record)
    finally:
        record.con.close()
