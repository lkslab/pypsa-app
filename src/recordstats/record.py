"""Opening a stored network record for lazy reads.

Networks are stored as datarecord parquet directories in the format PyPSA itself
owns. This is the read side's only door to `datarecord`. It refuses a stale or
malformed record as a `RecordReadError`, never as whatever datarecord, duckdb or
narwhals raise underneath.

Each call opens its own in-memory DuckDB workspace, and `recordstats.cache` decides
how long it lives. The record keeps its workspace alive, so only the record is held.
"""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from functools import cache
from typing import TYPE_CHECKING, Any

import duckdb
import pypsa
from datarecord import Record, Workspace
from datarecord.tools.pypsa import PyPSA
from pypsa.components.types import all_components

from recordstats.errors import CorruptRecordError, StaleRecordError

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

# A column such as `p1` or `efficiency2`: a per-port stem and its port.
_PORT_SUFFIX = re.compile(r"(.+?)(\d+)")

_ONE_PORT = frozenset({"controllable_one_port", "passive_one_port"})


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


def _as_dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def open_datarecord(path: Path) -> Record:
    """The record at `path`. No file is scanned until a frame is looked up.

    Raises `StaleRecordError` for a record without PyPSA's `schema.meta.attributes`,
    which every old-layout manifest lacks. The raw manifest is read first, since an
    older one may not validate under the current schema. The record keeps its
    workspace alive, so the caller holds the record alone.
    """
    manifest = path / "manifest.json"
    if manifest.is_file():
        try:
            doc = json.loads(manifest.read_text())
        except (ValueError, OSError) as exc:
            msg = "the stored record is malformed: its manifest could not be read"
            raise CorruptRecordError(msg) from exc
        meta = _as_dict(_as_dict(_as_dict(doc).get("schema")).get("meta"))
        if "attributes" not in meta:
            raise StaleRecordError
    workspace = Workspace()
    try:
        return workspace.at(str(path))
    except BaseException:
        workspace.close()
        raise


def load_network(path: Path) -> pypsa.Network:
    """Materialise the whole record at `path` as a `pypsa.Network`."""
    record = open_datarecord(path)
    try:
        return PyPSA.build(record)
    except Exception as exc:
        msg = "the stored network could not be read"
        raise CorruptRecordError(msg) from exc
    finally:
        record.workspace.close()


# -- PyPSA's port naming, mirrored from datarecord's pypsa tool -------------------


class _PortTable:
    """How PyPSA names one type's per-port columns, read from its bare registry."""

    def __init__(self, c: pypsa.Components) -> None:
        registered = frozenset(c.defaults.index)
        suffixed = [
            m.groups() for attr in registered if (m := _PORT_SUFFIX.fullmatch(attr))
        ]
        declared = frozenset(int(p) for stem, p in suffixed if stem == "bus")
        self.one_port = c.category in _ONE_PORT
        self.ports = frozenset({0}) if self.one_port else declared
        # Only Link and Process take ports beyond the declared ones.
        unsuffixed = getattr(type(c), "_unsuffixed_attrs", None)
        self.extends = unsuffixed is not None
        self.unsuffixed = frozenset(unsuffixed or ())
        self.stems = self.unsuffixed | {
            stem for stem, p in suffixed if int(p) in declared
        }

    def takes(self, port: int) -> bool:
        """Whether the type attaches at `port`."""
        return self.extends or port in self.ports

    def column(self, stem: str, port: int) -> str:
        """PyPSA's name for `stem` at `port`: `p`, `p1`, `efficiency`, `efficiency2`."""
        if self.one_port or (port == 1 and stem in self.unsuffixed):
            return stem
        return f"{stem}{port}"


@cache
def _tables() -> dict[str, _PortTable]:
    n = pypsa.Network()
    return {
        ct.name: _PortTable(n.components[ct.name]) for ct in all_components.values()
    }


@cache
def _per_port_stems() -> frozenset[str]:
    """Every attribute stem some PyPSA type carries once per port."""
    return frozenset().union(*(t.stems for t in _tables().values()))


def port_columns(c: pypsa.Components) -> dict[str, tuple[str, int]]:
    """`c`'s per-port pypsa columns, each as `(record stem, port)`.

    Port 0 is a one-port type's `bus` or a branch's `bus0`, 1 is `bus1`. A Link's
    `efficiency` is port 1 and `efficiencyN` port N.
    """
    table = _tables()[c.name]
    registered = c.defaults.index
    ports = [p for p in (int(p or 0) for p in c.ports) if table.takes(p)]
    return {
        name: (stem, port)
        for stem in sorted(_per_port_stems())
        for port in ports
        if (name := table.column(stem, port)) in registered
    }


# Mirrors datarecord's `_INTERNAL_RESULTS`: a port-less `p` is a Link's or
# Process's internal flow, which the record cannot store as `p`.
_INTERNAL_RESULTS = {"p": "p_internal"}
_INTERNAL_COLUMNS = {attr: name for name, attr in _INTERNAL_RESULTS.items()}


def pypsa_name(ctype: str, attribute: str, port: int | None = None) -> str:
    """The pypsa column of record `attribute` at `port`; names match otherwise."""
    if port is None:
        return _INTERNAL_COLUMNS.get(attribute, attribute)
    return _tables()[ctype].column(attribute, port)


def record_name(ctype: str, column: str) -> tuple[str, int | None]:
    """The record attribute and port of pypsa `column`; `(column, None)` if no port."""
    table = _tables()[ctype]
    stems = _per_port_stems()
    if table.one_port and column in stems:
        return column, 0
    if (m := _PORT_SUFFIX.fullmatch(column)) and m.group(1) in stems:
        port = int(m.group(2))
        if table.takes(port) and not table.one_port:
            return m.group(1), port
    if column in table.unsuffixed and not table.one_port:
        return column, 1
    return _INTERNAL_RESULTS.get(column, column), None
