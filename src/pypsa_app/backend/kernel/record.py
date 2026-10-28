"""The app's write-side door to `datarecord`.

Networks are stored as datarecord parquet directories in the format PyPSA
itself owns (`Network.to_datarecord` / `Network.from_datarecord`). Converting an
uploaded source file into a record, materialising a `pypsa.Network` back out of
it and sizing it on disk go through here. Opening a record for reads lives in
`recordstats.record`, and the record-doors import-linter contract keeps every
other app module off `datarecord`.

A record the app converted carries a `ConversionStamp` under the manifest's
`meta.pypsa_app` key, which is how a source file's record is told to be current
and where its provenance lives. `convert_to_record` writes one atomically, into
staging first and published by rename, so a scan never finds a half-written
record.

Write-side failures cross the door as `RecordError`, never as whatever pypsa, duckdb or
narwhals happened to raise underneath. Callers refuse a bad file on one
exception type instead of guessing at a library's exception tree. Their
messages are written for the user and name no path the app chose, since a
`ValueError` reaches the client verbatim (`utils.errors.sanitize_task_error`).
The underlying error stays chained, for the logs.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import uuid
import warnings
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import netCDF4
import openpyxl
import pypsa
import tables
from datarecord import connect, write_record
from pydantic import BaseModel, ValidationError
from pypsa.network.io.datarecord import (
    DatarecordExportError,
)

from pypsa_app.backend.errors import DomainError
from recordstats.record import open_record

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

logger = logging.getLogger(__name__)


# Ingest formats accepted anywhere in the app. Compared against a lowercased
# suffix, so matching stays case-insensitive.
SUPPORTED_SOURCE_SUFFIXES: frozenset[str] = frozenset({".nc", ".h5", ".xlsx"})

# Listed in error messages, so the user is told what the app does accept.
ACCEPTED_SOURCE_SUFFIXES = ", ".join(sorted(SUPPORTED_SOURCE_SUFFIXES))

# `.nc` and `.h5` sources are HDF5-backed and the local-mode task queue runs
# imports on a thread pool, and HDF5 is not thread-safe. Held only around the
# `pypsa.Network(source)` call below, reads of an already-written record are
# pure parquet and take no lock.
_source_load_lock = threading.Lock()


# A network's record sits next to its source with the source's suffix swapped
# for this one.
RECORD_SUFFIX = ".record"

_MANIFEST = "manifest.json"
_STAMP_KEY = "pypsa_app"

# What the app learns about a record after conversion (a carrier's sector, …)
# lives here, one JSON object per kind, beside the manifest.
ANNOTATIONS_DIR = "annotations"
_ANNOTATION_SUFFIX = ".json"
_ANNOTATION_KIND = re.compile(r"[a-z][a-z0-9_]{0,31}")

# Publishing swaps directories by rename, and two conversions of one source can
# overlap in a single process (the local-mode task queue is a thread pool).
_publish_lock = threading.Lock()


class RecordError(DomainError):
    """A network and a record could not be turned into one another."""

    status_code = 422


class SourceLoadError(RecordError):
    """An ingest source file could not be read as a network."""


class RecordWriteError(RecordError):
    """A network could not be converted into a record."""


class TransientRecordError(RecordError):
    """A record could not be written for a reason that may pass, so it is retried."""


_TRANSIENT_DETAIL = "the record could not be written"


class RecordBuildError(RecordError):
    """A record could not be materialised back into a network."""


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
    except OSError as exc:
        raise TransientRecordError(_TRANSIENT_DETAIL) from exc
    except Exception as exc:
        msg = "the network could not be converted into a record"
        raise RecordWriteError(msg) from exc


# Bumped whenever the record a conversion writes changes shape, so every
# record stamped with an older number is converted again from its source.
RECORD_FORMAT: int = 1


class ConversionStamp(BaseModel):
    """What a conversion knows about its record, kept in the record's manifest.

    `source_size` and `source_mtime_ns` are the source file's stat when it was
    read, so a record is current exactly while they still match the file.
    """

    format: int
    name: str
    origin: Literal["converted", "upload"]
    source_path: str | None = None
    source_size: int | None = None
    source_mtime_ns: int | None = None
    run_id: str | None = None
    # Whether `name` was given by the run that wrote the source (a scenario's
    # name, a pathway horizon's file name) rather than read off the network:
    # what makes a run's record one of its scenario networks. None on a
    # record stamped before the field existed.
    named: bool | None = None
    rename_note: str | None = None
    # The ISO 4217 code the record's costs are in, the producing workflow's;
    # none for an upload, or a record converted before stamps carried one.
    currency: str | None = None


def _read_manifest(record_dir: Path) -> dict[str, Any] | None:
    """The raw manifest JSON, `None` when absent or unreadable.

    Raw rather than through datarecord: a scan reads every directory's
    manifest and must neither open a record nor fail on a malformed one.
    """
    try:
        data = json.loads((record_dir / _MANIFEST).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def is_record_dir(path: Path) -> bool:
    """Whether `path` is a PyPSA datarecord directory, by its manifest alone."""
    manifest = _read_manifest(path)
    meta = manifest.get("meta") if manifest else None
    return isinstance(meta, dict) and isinstance(meta.get("pypsa"), dict)


def read_stamp(record_dir: Path) -> ConversionStamp | None:
    """The record's `ConversionStamp`, `None` for a record the app did not convert.

    A stamp that no longer validates is an app conversion by an older format:
    it keeps the origin and name that still parse and has no source stat, so
    any source for it is due again.
    """
    manifest = _read_manifest(record_dir)
    meta = manifest.get("meta") if manifest else None
    raw = meta.get(_STAMP_KEY) if isinstance(meta, dict) else None
    if raw is None:
        return None
    try:
        return ConversionStamp.model_validate(raw)
    except ValidationError:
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
    """An opaque token that changes whenever the record is rewritten.

    The manifest's mtime in nanoseconds, as a decimal string; the scanner reads
    it back as a time, so it stays that.
    """
    return str((record_dir / _MANIFEST).stat().st_mtime_ns)


def record_state(record_dir: Path) -> str:
    """The record version joined with every annotation's own mtime: what a
    cache of anything read off the record and its annotations keys on."""
    annotations = record_dir / ANNOTATIONS_DIR
    stamps = (
        f":{p.stem}={p.stat().st_mtime_ns}"
        for p in sorted(annotations.glob(f"*{_ANNOTATION_SUFFIX}"))
        if annotations.is_dir()
    )
    return record_version(record_dir) + "".join(stamps)


def _annotation_path(record_dir: Path, kind: str) -> Path:
    if not _ANNOTATION_KIND.fullmatch(kind):
        msg = f"annotation kind {kind!r} must be a short lowercase word"
        raise ValueError(msg)
    return record_dir / ANNOTATIONS_DIR / f"{kind}{_ANNOTATION_SUFFIX}"


def read_annotation(record_dir: Path, kind: str) -> dict[str, Any] | None:
    """The annotation `kind` written beside the record's manifest, `None` when
    there is none or it does not parse as an object."""
    path = _annotation_path(record_dir, kind)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_annotation(record_dir: Path, kind: str, payload: Mapping[str, Any]) -> None:
    """Write the annotation `kind` atomically (a sibling temp file, then a
    rename), under `annotations/` inside the record directory. datarecord reads
    a record by its manifest alone, so the directory is invisible to it, and a
    re-conversion, which replaces the whole record, drops it with the record.
    An `OSError` is a `TransientRecordError`.
    """
    target = _annotation_path(record_dir, kind)
    try:
        target.parent.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", dir=target.parent, prefix=f".{kind}-", suffix=".tmp", delete=False
        ) as handle:
            json.dump(dict(payload), handle)
            staged = Path(handle.name)
        staged.replace(target)
    except OSError as exc:
        raise TransientRecordError(_TRANSIENT_DETAIL) from exc


def rename_note(renames: Mapping[str, Mapping[str, str]]) -> str | None:
    """The client-facing note on names pypsa suffixed on load, `None` when clean.

    Counts per component type, in the order the loader reported them.
    """
    counts = [(component, len(names)) for component, names in renames.items() if names]
    total = sum(count for _, count in counts)
    if not total:
        return None
    breakdown = ", ".join(f"{component} {count}" for component, count in counts)
    if total == 1:
        return f"1 clashing name was suffixed with its component type: {breakdown}."
    return (
        f"{total} clashing names were suffixed with their component type: {breakdown}."
    )


def _stamp_manifest(record_dir: Path, stamp: ConversionStamp) -> None:
    manifest = json.loads((record_dir / _MANIFEST).read_text())
    manifest.setdefault("meta", {})[_STAMP_KEY] = stamp.model_dump()
    (record_dir / _MANIFEST).write_text(json.dumps(manifest))


def restamp(record_dir: Path, stamp: ConversionStamp) -> None:
    """Replace a published record's stamp, keeping the record's version.

    For a stamp that gains a fact about an unchanged record (its currency):
    the manifest is swapped in whole, so a concurrent read sees the old or
    the new one, and keeps its mtime, so nothing keyed on `record_version`
    (summaries, annotations, seeds) is redone. An `OSError` is the caller's.
    """
    path = record_dir / _MANIFEST
    before = path.stat()
    manifest = json.loads(path.read_text())
    manifest.setdefault("meta", {})[_STAMP_KEY] = stamp.model_dump()
    staged = path.with_name(f".{_MANIFEST}.{uuid.uuid4().hex}")
    try:
        staged.write_text(json.dumps(manifest))
        os.utime(staged, ns=(before.st_atime_ns, before.st_mtime_ns))
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


# pypsa's default `Network.name`, what a file whose author never set one
# carries; a literal in pypsa, not a constant it exports.
_PYPSA_UNNAMED = "Unnamed Network"


def _own_name(raw: str | None) -> str:
    """The file's own name; blank and pypsa's placeholder count as absent."""
    name = (raw or "").strip()
    return "" if name == _PYPSA_UNNAMED else name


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
    name: str | None = None,
    currency: str | None = None,
) -> ConversionStamp:
    """Convert the network file `source` into a stamped record at `dest`.

    The record lists under `name` when given (a bundle run names each
    scenario's network after the scenario), else under the network's own name,
    else under the file's stem. `currency` is the ISO code the producing
    workflow costs in, kept for the charts; an upload has none.
    The record is written and stamped under `staging_root`, then published by
    rename, so `dest` is either absent, the old record, or the whole new one.
    `staging_root` must share a filesystem with `dest`. With `replace` an
    existing `dest` is swapped out; without it, it is a `FileExistsError`. A
    conversion that loses a publish race to another process leaves the winner's
    record in place and returns normally with `replace`, and is a
    `FileExistsError` without it.
    An `OSError` from staging, writing or publishing is a `TransientRecordError`;
    a source that cannot be loaded stays a permanent `SourceLoadError`.
    `source` is only read. Its stat is taken before the read, so a file that
    changes mid-conversion leaves a record that reads as stale.
    """
    stat = source.stat()
    n, renames = load_source_network(source, display_name=display_name)
    stamp = ConversionStamp(
        format=RECORD_FORMAT,
        name=name or _own_name(n.name) or Path(display_name).stem,
        named=name is not None,
        origin=origin,
        source_path=source_path,
        source_size=stat.st_size,
        source_mtime_ns=stat.st_mtime_ns,
        run_id=str(run_id) if run_id else None,
        rename_note=rename_note(renames),
        currency=currency,
    )
    token = uuid.uuid4().hex
    staged = staging_root / token
    aside = staging_root / f"{token}.old"
    try:
        staging_root.mkdir(parents=True, exist_ok=True)
        write_network_record(n, staged)
        _stamp_manifest(staged, stamp)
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
        raise TransientRecordError(_TRANSIENT_DETAIL) from exc
    finally:
        # datarecord's own sibling staging dir survives a failed write.
        for leftover in (staged, aside, staging_root / f"{token}.staging"):
            shutil.rmtree(leftover, ignore_errors=True)
    return stamp


def _has_network_attribute(path: Path) -> bool:
    with _source_load_lock, netCDF4.Dataset(path) as ds:
        return any(name.startswith("network_") for name in ds.ncattrs())


def _has_network_node(path: Path) -> bool:
    with _source_load_lock, tables.open_file(str(path), "r") as store:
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
    """Whether `path` looks like a PyPSA network, from its header alone.

    Never raises: a file whose header cannot be read is not a network. The
    suffix picks the check (netCDF `network_*` global attribute, HDF5 root
    `network` node, `network` sheet), so a weather cutout is refused before
    anything loads it.
    """
    sniff = _SNIFFERS.get(path.suffix.lower())
    if sniff is None:
        return False
    try:
        return sniff(path)
    except Exception:
        logger.debug("header of %s is not readable", path.name, exc_info=True)
        return False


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
