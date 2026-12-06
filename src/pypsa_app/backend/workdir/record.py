"""The app's write-side door to `datarecord`.

Write-side failures cross the door as `UnprocessableError` (`UnavailableError` when a
retry may
succeed), with user-facing messages that name no app-chosen path.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import shutil
import tempfile
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import netCDF4
import openpyxl
import pandas as pd
import pypsa
import tables
from datarecord import Workspace
from datarecord.tools.base import UnsupportedRecordError
from datarecord.tools.pypsa import PyPSA
from pydantic import BaseModel, ValidationError

from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from pypsa_app.backend.utils.hdf5 import HDF5_LOCK

if TYPE_CHECKING:
    from collections.abc import Iterator

logger = logging.getLogger(__name__)


# Ingest formats accepted anywhere in the app, in the rank order of sources sharing a
# record path.
SUPPORTED_SOURCE_SUFFIXES: tuple[str, ...] = (".nc", ".h5", ".xlsx")

# Listed in error messages, so the user is told what the app does accept.
ACCEPTED_SOURCE_SUFFIXES = ", ".join(sorted(SUPPORTED_SOURCE_SUFFIXES))

# A record sits next to its source with the source's suffix swapped for this one.
RECORD_SUFFIX = ".record"

_MANIFEST = "manifest.json"
_STAMP_KEY = "pypsa_app"

# Publishing swaps directories by rename, and two conversions of one source can
# overlap in a single process (the local-mode task queue is a thread pool).
_publish_lock = threading.Lock()


_TRANSIENT_DETAIL = "the record could not be written"


def load_source_network(
    path: Path, *, display_name: str | None = None
) -> pypsa.Network:
    """Read an uploaded source file as a network."""
    try:
        with HDF5_LOCK, _dispatchable(path) as source:
            n = pypsa.Network(str(source))
    except Exception as exc:
        msg = f"{display_name or path.name} could not be read as a network"
        raise UnprocessableError(msg) from exc
    return n


@contextmanager
def _dispatchable(path: Path) -> Iterator[Path]:
    """`path`, behind a lowercased-suffix symlink when its real one is uppercased, since
    pypsa reads by suffix."""
    suffix = path.suffix.lower()
    if path.suffix == suffix:
        yield path
        return
    with tempfile.TemporaryDirectory() as scratch:
        link = Path(scratch) / f"source{suffix}"
        link.symlink_to(path.resolve())
        yield link


def _require_timestamp_snapshots(n: pypsa.Network) -> None:
    """Refuse a network whose snapshots are not datetimes, which datarecord stores."""
    snapshots = n.snapshots
    if isinstance(snapshots, pd.MultiIndex):
        snapshots = snapshots.get_level_values("timestep")
    if isinstance(snapshots, pd.DatetimeIndex):
        return
    # PyPSA's default is the single placeholder snapshot "now".
    found = (
        "the default placeholder"
        if list(snapshots) == ["now"]
        else f"of type {snapshots.dtype}"
    )
    msg = (
        "the record format needs timestamp snapshots; "
        f"this network's snapshots are {found}"
    )
    raise UnprocessableError(msg)


# datarecord declares each custom column as a schema name.
_SCHEMA_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_NAME_BREAK = re.compile(r"[^A-Za-z0-9_]+")


def _conform_custom_columns(n: pypsa.Network) -> None:
    """Join the words of a custom static column's name with `_` where datarecord would
    refuse the name, as it does a link column called `energy to power ratio`.

    A name that still breaks the rule, or that another column or a component
    attribute holds, is left for datarecord to refuse.
    """
    for c in n.components:
        renames: dict[str, str] = {}
        for column in c.static.columns:
            if column in c.defaults.index or _SCHEMA_NAME.fullmatch(str(column)):
                continue
            name = _NAME_BREAK.sub("_", str(column)).strip("_")
            # An attribute that is only a series has no static column.
            taken = (
                name in c.static.columns
                or name in c.defaults.index
                or name in renames.values()
            )
            if _SCHEMA_NAME.fullmatch(name) and not taken:
                renames[column] = name
        if renames:
            c.static = c.static.rename(columns=renames)


def write_network_record(
    n: pypsa.Network, dest: Path, *, stamp: ConversionStamp | None = None
) -> None:
    """Persist `n` as a standalone record directory at `dest`, carrying `stamp`.

    Raises `FileExistsError` if `dest` exists, `UnprocessableError` if refused.
    """
    _require_timestamp_snapshots(n)
    _conform_custom_columns(n)
    ws = Workspace()
    try:
        record = PyPSA.to_datarecord(n, ws.con)
        meta: dict[str, Any] | None = (
            {_STAMP_KEY: stamp.model_dump()} if stamp else None
        )
        ws.write(record, uri=str(dest), meta=meta)
    except FileExistsError:
        raise
    except (UnsupportedRecordError, ValueError) as exc:
        raise UnprocessableError(str(exc)) from exc
    except OSError as exc:
        raise UnavailableError(_TRANSIENT_DETAIL) from exc
    except Exception as exc:
        msg = "the network could not be converted into a record"
        raise UnprocessableError(msg) from exc
    finally:
        ws.close()


# Bumped when the record a conversion writes changes shape, so older records convert
# again.
RECORD_FORMAT: int = 2

PYPSA_DEFAULT_NAME = "Unnamed Network"
"""The name PyPSA gives a network that was never named."""


def network_name(name: str) -> str:
    """`name`, or `""` when it is PyPSA's placeholder for an unnamed network."""
    return "" if name == PYPSA_DEFAULT_NAME else name


class ConversionStamp(BaseModel):
    """What a conversion knows about its record, kept in the record's manifest."""

    format: int
    name: str
    origin: Literal["converted", "upload"]
    source_path: str | None = None
    source_size: int | None = None
    source_mtime_ns: int | None = None
    run_id: str | None = None
    currency: str | None = None


def _read_manifest(record_dir: Path) -> dict[str, Any] | None:
    """The raw manifest JSON, `None` when absent or unreadable."""
    try:
        data = json.loads((record_dir / _MANIFEST).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _is_a3_manifest(manifest: dict[str, Any]) -> bool:
    schema = manifest.get("schema")
    meta = schema.get("meta") if isinstance(schema, dict) else None
    return isinstance(meta, dict) and meta.get("format") == "pypsa-parquet"


def _is_old_manifest(manifest: dict[str, Any]) -> bool:
    meta = manifest.get("meta")
    return isinstance(meta, dict) and isinstance(meta.get("pypsa"), dict)


def is_current_layout(manifest: dict[str, Any]) -> bool:
    """Whether `manifest` has the datarecord layout the app reads, not the fork's."""
    return _is_a3_manifest(manifest)


def is_record_dir(path: Path) -> bool:
    """Whether `path` is a PyPSA datarecord directory, by its manifest alone.

    A fork-era manifest still counts, so the listing finds it and reconverts it.
    """
    manifest = _read_manifest(path)
    return manifest is not None and (
        _is_a3_manifest(manifest) or _is_old_manifest(manifest)
    )


def read_stamp(record_dir: Path) -> ConversionStamp | None:
    """The record's `ConversionStamp`, `None` for a record the app did not convert."""
    manifest = _read_manifest(record_dir)
    if manifest is None:
        return None
    meta = manifest.get("meta")
    raw = meta.get(_STAMP_KEY) if isinstance(meta, dict) else None
    if raw is None:
        return None
    if _is_old_manifest(manifest) and not _is_a3_manifest(manifest):
        # Stale whatever its stamp says, but its identity still lists.
        return _degraded(raw)
    try:
        return ConversionStamp.model_validate(raw)
    except ValidationError:
        return _degraded(raw)


def _degraded(raw: object) -> ConversionStamp:
    """A `format=0` stamp keeping what `raw` still says of the record's identity."""
    if not isinstance(raw, dict):
        return ConversionStamp(format=0, name="", origin="converted")
    name = raw.get("name")
    origin = raw.get("origin")
    source_path = raw.get("source_path")
    return ConversionStamp(
        format=0,
        source_path=source_path if isinstance(source_path, str) else None,
        name=name if isinstance(name, str) else "",
        origin="upload" if origin == "upload" else "converted",
    )


def record_version(record_dir: Path) -> str:
    """An opaque token that changes whenever the record is rewritten."""
    return str((record_dir / _MANIFEST).stat().st_mtime_ns)


def convert_to_record(  # noqa: PLR0913
    source: Path,
    dest: Path,
    *,
    staging_root: Path,
    origin: Literal["converted", "upload"],
    source_path: str | None,
    run_id: uuid.UUID | None,
    display_name: str,
    replace: bool,
    currency: str | None,
) -> ConversionStamp:
    """Convert the network file `source` into a stamped record at `dest`, published by
    rename.

    `staging_root` must share a filesystem with `dest`. An existing `dest` is a
    `FileExistsError`
    unless `replace`. An `OSError` is an `UnavailableError`, an unloadable source an
    `UnprocessableError`.
    """
    stat = source.stat()
    n = load_source_network(source, display_name=display_name)
    stamp = ConversionStamp(
        format=RECORD_FORMAT,
        name=network_name(n.name) or Path(display_name).stem,
        origin=origin,
        source_path=source_path,
        source_size=stat.st_size,
        source_mtime_ns=stat.st_mtime_ns,
        run_id=str(run_id) if run_id else None,
        currency=currency,
    )
    token = uuid.uuid4().hex
    staged = staging_root / token
    aside = staging_root / f"{token}.old"
    try:
        staging_root.mkdir(parents=True, exist_ok=True)
        write_network_record(n, staged, stamp=stamp)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with _publish_lock:
            if dest.exists():
                if not replace:
                    raise FileExistsError(dest)  # noqa: TRY301  # passed through below
                # Another process may have moved dest first: nothing to set aside.
                with contextlib.suppress(FileNotFoundError):
                    dest.rename(aside)
            try:
                staged.rename(dest)
            except OSError:
                if dest.exists():
                    if not replace:
                        # The caller picked a free name that was taken meanwhile.
                        raise FileExistsError(dest) from None
                    # Another process published between the check and the rename.
                    # Its record stands, and `aside` is dropped below.
                    return stamp
                if aside.exists():
                    aside.rename(dest)
                raise
    except FileExistsError:
        raise
    except OSError as exc:
        raise UnavailableError(_TRANSIENT_DETAIL) from exc
    finally:
        for leftover in (staged, aside):
            shutil.rmtree(leftover, ignore_errors=True)
    return stamp


def _has_network_attribute(path: Path) -> bool:
    with HDF5_LOCK, netCDF4.Dataset(path) as ds:
        return any(name.startswith("network_") for name in ds.ncattrs())


def _has_network_node(path: Path) -> bool:
    with HDF5_LOCK, tables.open_file(str(path), "r") as store:
        return "/network" in store


def _has_network_sheet(path: Path) -> bool:
    book = openpyxl.load_workbook(path, read_only=True)
    try:
        return "network" in book.sheetnames
    finally:
        book.close()


_SNIFFERS = {
    ".nc": _has_network_attribute,
    ".h5": _has_network_node,
    ".xlsx": _has_network_sheet,
}


def is_network_source(path: Path) -> bool:
    """Whether `path` looks like a PyPSA network, from its header alone. Never
    raises."""
    sniff = _SNIFFERS.get(path.suffix.lower())
    if sniff is None:
        return False
    try:
        return sniff(path)
    except Exception:
        logger.debug("header of %s is not readable", path.name, exc_info=True)
        return False
