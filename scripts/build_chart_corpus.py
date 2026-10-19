"""Build the chart corpus: one record per entry of `tests/corpus/manifest.yaml`.

Each entry's network is resolved from its origin (a local file, a download, a
pypsa example or a builder callable) and converted through the app's own
write-side door, `kernel.record.convert_to_record`, into
`<out>/<slug>.record`, stamped with the source's size and mtime. A record
whose stamp still matches its source is skipped, so the script is cheap to
rerun; `--force` rebuilds anyway. A local source that this machine does not
have is "skipped (source absent)", never an error, since the manifest also
lists the user's private runs.

Downloads and exports land under `<out>/.sources/<slug>/`, staging under
`<out>/.staging/`. A `url` origin's download is verified against its sha256
when the manifest records one, and the observed digest is printed when it does
not, to be copied in. An archive download (`member` set) is extracted with the
first of `bsdtar`, `unrar` or `7z` on PATH, else the `unrar.cffi` module when
importable (`uv run --with unrar-cffi ...`); otherwise the entry is skipped.

    uv run python scripts/build_chart_corpus.py --out data/chart-corpus
    uv run python scripts/build_chart_corpus.py --out data/chart-corpus --only toy-slug
    uv run python scripts/build_chart_corpus.py --out data/chart-corpus --dry-run

Paths in the manifest are repo-relative or `~`-prefixed; `--repo-root` says
which checkout the repo-relative ones mean (default: the one running this).
Exit 0 unless a build failed.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import logging
import re
import shutil
import sys
import time
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import httpx
import pandas as pd

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from pypsa_app.backend.kernel.record import (  # noqa: E402
    RECORD_FORMAT,
    RECORD_SUFFIX,
    ConversionStamp,
    RecordError,
    RecordWriteError,
    convert_to_record,
    is_record_dir,
    read_stamp,
    record_size,
)
from pypsa_app.backend.process.command import CommandError, run_command  # noqa: E402
from pypsa_app.backend.services.statistics.support import RESULT_OUTPUTS  # noqa: E402
from recordstats.views import record_sql  # noqa: E402
from tests.corpus.manifest import CorpusEntry, CorpusOrigin, load_manifest  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    import pypsa

logger = logging.getLogger("chart-corpus")

Status = Literal[
    "built",
    "skipped-exists",
    "skipped-absent",
    "skipped-large",
    "failed",
    "dry-run",
]

DOWNLOAD_TIMEOUT = 600.0
EXTRACT_TIMEOUT = 300.0
_CALLABLE = re.compile(r"^(?P<module>[\w.]+):(?P<name>\w+)(?:\['(?P<key>[^']+)'\])?$")


class SourceAbsent(Exception):  # noqa: N818  # a status, not an error condition
    """The entry's source is not on this machine or cannot be produced here."""


@dataclass
class Row:
    """One line of the final table."""

    slug: str
    status: Status
    detail: str = ""
    seconds: float = 0.0
    size: int | None = None
    solved: bool | None = None
    periods: tuple[int, ...] = ()
    snapshots: int | None = None


@dataclass(frozen=True)
class Options:
    out: Path
    repo_root: Path
    force: bool
    dry_run: bool
    skip_large: bool


# --- source resolution --------------------------------------------------------


def local_source(origin: CorpusOrigin, repo_root: Path) -> Path:
    """The manifest path under `~` or `repo_root`; absent raises `SourceAbsent`."""
    raw = Path(str(origin.path))
    path = raw.expanduser() if str(raw).startswith("~") else raw
    if not path.is_absolute():
        path = repo_root / path
    if not path.is_file():
        msg = f"source absent: {path}"
        raise SourceAbsent(msg)
    return path


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(url: str, dest: Path) -> None:
    """Stream `url` into `dest`, whole or not at all."""
    part = dest.with_name(dest.name + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with (
        httpx.stream("GET", url, follow_redirects=True, timeout=DOWNLOAD_TIMEOUT) as r,
        part.open("wb") as handle,
    ):
        r.raise_for_status()
        for chunk in r.iter_bytes():
            handle.write(chunk)
    part.replace(dest)


def _extract_with_tool(archive: Path, member: str, into: Path) -> bool:
    """Extract `member` from `archive` into `into` with a PATH tool; False when none."""
    commands: list[list[str]] = []
    if shutil.which("bsdtar"):
        commands.append(["bsdtar", "-xf", str(archive), "-C", str(into), member])
    if shutil.which("unrar"):
        commands.append(["unrar", "x", "-o+", "-y", str(archive), member, f"{into}/"])
    if shutil.which("7z"):
        commands.append(["7z", "x", "-y", f"-o{into}", str(archive), member])
    if not commands:
        return False
    run_command(commands[0], cwd=into, timeout=EXTRACT_TIMEOUT)
    return True


def _extract_with_module(archive: Path, member: str, into: Path) -> bool:
    """Extract `member` with `unrar.cffi` when it is importable; False when not."""
    try:
        from unrar.cffi import rarfile  # noqa: PLC0415  # optional, only for archives
    except ImportError:
        return False
    data = rarfile.RarFile(str(archive)).read(member)
    target = into / member
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return True


def url_source(origin: CorpusOrigin, sources: Path, *, force: bool) -> Path:
    """The downloaded (and extracted) network under `sources`, verified."""
    url = str(origin.url)
    archive = sources / (Path(httpx.URL(url).path).name or "download")
    if origin.member and archive.name == "content":
        # Zenodo's file links end in `/content`; keep the archive's own name.
        archive = sources / Path(httpx.URL(url).path).parts[-2]
    if force or not archive.is_file():
        logger.info("downloading %s", url)
        download(url, archive)
    observed = sha256_of(archive)
    if origin.sha256 is None:
        logger.warning("%s: no sha256 in the manifest; observed %s", url, observed)
    elif observed != origin.sha256:
        msg = f"sha256 mismatch for {url}: manifest {origin.sha256}, got {observed}"
        raise ValueError(msg)
    if origin.member is None:
        return archive
    target = sources / origin.member
    if force or not target.is_file():
        extracted = sources / "extracted"
        extracted.mkdir(parents=True, exist_ok=True)
        if not (
            _extract_with_tool(archive, origin.member, extracted)
            or _extract_with_module(archive, origin.member, extracted)
        ):
            msg = (
                "no archive extractor: install bsdtar, unrar or 7z, or run under"
                " `uv run --with unrar-cffi`"
            )
            raise SourceAbsent(msg)
        target.parent.mkdir(parents=True, exist_ok=True)
        (extracted / origin.member).replace(target)
        shutil.rmtree(extracted, ignore_errors=True)
    return target


def _export(network: pypsa.Network, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part.nc")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        network.export_to_netcdf(str(part))
    part.replace(dest)
    return dest


def example_source(origin: CorpusOrigin, sources: Path, *, force: bool) -> Path:
    """`pypsa.examples.<name>` exported once to netcdf under `sources`."""
    dest = sources / f"{origin.name}.nc"
    if dest.is_file() and not force:
        return dest
    # Lazy: the helper pulls in the app's database layer, only needed for this kind.
    from tests.helpers.networks import example_network  # noqa: PLC0415

    logger.info("exporting pypsa example %s", origin.name)
    return _export(example_network(str(origin.name)), dest)


def builder_callable(spec: str) -> Callable[[], pypsa.Network]:
    """The `module:name` or `module:name['key']` the spec names, imported."""
    match = _CALLABLE.match(spec)
    if match is None:
        msg = f"builder {spec!r} is not module:name or module:name['key']"
        raise ValueError(msg)
    module = importlib.import_module(match["module"])
    target = getattr(module, match["name"])
    if match["key"] is not None:
        target = target[match["key"]]
    if not callable(target):
        msg = f"builder {spec!r} is not callable"
        raise TypeError(msg)
    built: Callable[[], pypsa.Network] = target
    return built


def builder_source(
    origin: CorpusOrigin, sources: Path, slug: str, *, force: bool
) -> Path:
    """The builder's network exported once to netcdf under `sources`."""
    dest = sources / f"{slug}.nc"
    if dest.is_file() and not force:
        return dest
    logger.info("building %s", origin.callable)
    return _export(builder_callable(str(origin.callable))(), dest)


def resolve_source(entry: CorpusEntry, options: Options) -> Path:
    """The network file for `entry`, produced or fetched as its origin says."""
    origin = entry.origin
    sources = options.out / ".sources" / entry.slug
    if origin.kind == "local":
        return local_source(origin, options.repo_root)
    if origin.kind == "url":
        return url_source(origin, sources, force=options.force)
    if origin.kind == "pypsa-example":
        return example_source(origin, sources, force=options.force)
    return builder_source(origin, sources, entry.slug, force=options.force)


# --- conversion ----------------------------------------------------------------


def is_current(dest: Path, source: Path) -> bool:
    """Whether the record at `dest` was converted from `source` as it is now."""
    if not is_record_dir(dest):
        return False
    stamp = read_stamp(dest)
    if stamp is None or stamp.format != RECORD_FORMAT:
        return False
    stat = source.stat()
    return bool(
        stamp.source_size == stat.st_size and stamp.source_mtime_ns == stat.st_mtime_ns
    )


def describe_record(row: Row, dest: Path) -> None:
    """Fill the row's size, solved flag, periods and snapshot count from `dest`."""
    row.size = record_size(dest)
    with record_sql(dest) as sql:
        row.solved = bool(sql.outputs & RESULT_OUTPUTS)
        row.periods = tuple(p.period for p in sql.meta.periods)
        row.snapshots = sql.snapshot_count


def convert(
    entry: CorpusEntry, source: Path, dest: Path, options: Options
) -> ConversionStamp:
    """Convert `source` into the record at `dest` through the app's write door."""
    logger.info("converting %s -> %s", source, dest)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return convert_to_record(
            source,
            dest,
            staging_root=options.out / ".staging",
            origin="converted",
            source_path=entry.origin.describe(),
            run_id=None,
            display_name=entry.title,
            replace=True,
        )


def prepared_path(entry: CorpusEntry, source: Path, options: Options) -> Path:
    """Where a repaired copy of `source` goes; named by the source's stat.

    A changed source gets a new name, so the stamp check against the copy
    stays honest, and the copies of older sources are dropped here.
    """
    stat = source.stat()
    sources = options.out / ".sources" / entry.slug
    path = sources / f"prepared-{stat.st_size}-{stat.st_mtime_ns}.nc"
    for stale in sources.glob("prepared-*.nc"):
        if stale != path:
            stale.unlink()
    return path


def prepare(source: Path, dest: Path) -> str:
    """Write `source` to `dest` with the repairs the record door needs; say which.

    Two repairs, both of what a user would have to do before an upload:
    carriers that components name but `n.carriers` does not declare are
    declared, and a custom attribute that several components carry under one
    name with different dtypes (pypsa-earth's `dc`, bool on Line and float on
    Link) is cast to one dtype, since a record declares each name once.
    """
    import pypsa  # noqa: PLC0415  # only loaded when a repair is needed

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        n = pypsa.Network(str(source))
    repairs = [declare_carriers(n), harmonise_custom_attributes(n)]
    _export(n, dest)
    return "; ".join(r for r in repairs if r) or "nothing to repair"


def declare_carriers(n: pypsa.Network) -> str:
    """Declare every carrier a component names; the names declared, or ``."""
    named: set[str] = set()
    for c in n.components:
        if "carrier" in c.static:
            named |= set(c.static["carrier"].dropna()) - {""}
    declared = set(n.c.carriers.static.index.get_level_values("name"))
    missing = sorted(named - declared)
    if not missing:
        return ""
    n.add("Carrier", missing)
    return f"declared carriers {missing}"


def harmonise_custom_attributes(n: pypsa.Network) -> str:
    """Give a custom attribute one dtype across components; the casts made, or ``."""
    holders: dict[str, list[str]] = {}
    for c in n.components:
        for column in c.static.columns:
            if column not in c.defaults.index:
                holders.setdefault(column, []).append(c.name)
    casts: list[str] = []
    for attr, components in holders.items():
        dtypes = {str(n.components[name].static[attr].dtype) for name in components}
        if len(dtypes) == 1:
            continue
        numeric = all(
            pd.api.types.is_bool_dtype(n.components[name].static[attr])
            or pd.api.types.is_numeric_dtype(n.components[name].static[attr])
            for name in components
        )
        target = "float64" if numeric else "str"
        for name in components:
            static = n.components[name].static
            if str(static[attr].dtype) != target:
                casts.append(f"{name}.{attr} {static[attr].dtype}->{target}")
                static[attr] = static[attr].astype(target)
    return f"cast {', '.join(casts)}" if casts else ""


def build_entry(entry: CorpusEntry, options: Options) -> Row:
    """Resolve, convert and describe one entry; every outcome is a `Row`."""
    row = Row(slug=entry.slug, status="failed")
    dest = options.out / f"{entry.slug}{RECORD_SUFFIX}"
    started = time.perf_counter()
    if entry.large and options.skip_large:
        row.status = "skipped-large"
        return row
    if options.dry_run:
        row.status = "dry-run"
        row.detail = dry_run_detail(entry, options, dest)
        return row
    try:
        source = resolve_source(entry, options)
        prepared = prepared_path(entry, source, options)
        candidate = prepared if prepared.is_file() else source
        if not options.force and is_current(dest, candidate):
            row.status = "skipped-exists"
        else:
            notes: list[str] = []
            try:
                stamp = convert(entry, candidate, dest, options)
            except RecordWriteError as exc:
                if candidate is not source:
                    raise
                # The file as written does not pass the record door; a
                # declared-and-harmonised copy usually does.
                notes.append(f"prepared ({exc}): {prepare(source, prepared)}")
                stamp = convert(entry, prepared, dest, options)
            row.status = "built"
            if stamp.rename_note:
                notes.append(stamp.rename_note)
            row.detail = " ".join(notes)
        describe_record(row, dest)
        if row.solved is not None and row.solved != entry.solved:
            logger.warning(
                "%s: manifest says solved=%s but the record says %s",
                entry.slug,
                entry.solved,
                row.solved,
            )
    except SourceAbsent as exc:
        row.status = "skipped-absent"
        row.detail = str(exc)
    except (RecordError, CommandError, httpx.HTTPError, OSError, ValueError) as exc:
        row.status = "failed"
        row.detail = f"{type(exc).__name__}: {exc}"
        logger.warning("%s failed", entry.slug, exc_info=True)
    except Exception as exc:  # a builder may raise anything; reported in the row
        row.status = "failed"
        row.detail = f"{type(exc).__name__}: {exc}"
        logger.warning("%s failed", entry.slug, exc_info=True)
    row.seconds = time.perf_counter() - started
    return row


def dry_run_detail(entry: CorpusEntry, options: Options, dest: Path) -> str:
    """What a real run would do for `entry`, without touching the network."""
    origin = entry.origin
    if origin.kind == "local":
        try:
            source = local_source(origin, options.repo_root)
        except SourceAbsent:
            return f"source absent ({origin.path})"
        state = "current" if is_current(dest, source) else "would convert"
        return f"{state} from {source}"
    cached = options.out / ".sources" / entry.slug
    if origin.kind == "url":
        return f"would download {origin.url}" + (
            f" and extract {origin.member}" if origin.member else ""
        )
    if origin.kind == "pypsa-example":
        return f"would export example {origin.name} under {cached}"
    return f"would build {origin.callable} under {cached}"


# --- reporting -------------------------------------------------------------------


_KIB = 1024.0


def human_size(size: int | None) -> str:
    if size is None:
        return "-"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < _KIB or unit == "GB":
            return f"{value:.0f}{unit}" if unit == "B" else f"{value:.1f}{unit}"
        value /= _KIB
    return f"{value:.1f}GB"


def render_table(rows: Sequence[Row]) -> str:
    header = ("slug", "status", "size", "seconds", "solved", "periods", "snapshots")
    body = [
        (
            row.slug,
            row.status,
            human_size(row.size),
            f"{row.seconds:.1f}",
            "-" if row.solved is None else str(row.solved).lower(),
            ",".join(map(str, row.periods)) or "-",
            "-" if row.snapshots is None else str(row.snapshots),
        )
        for row in rows
    ]
    widths = [
        max(len(cell) for cell in column) for column in zip(header, *body, strict=True)
    ]
    lines = ["  ".join(cell.ljust(w) for cell, w in zip(header, widths, strict=True))]
    lines.extend(
        "  ".join(cell.ljust(w) for cell, w in zip(line, widths, strict=True))
        for line in body
    )
    lines.extend(f"  {row.slug}: {row.detail}" for row in rows if row.detail)
    return "\n".join(lines)


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, required=True, help="corpus directory")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO,
        help="checkout that repo-relative manifest paths mean (default: this one)",
    )
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="SLUG",
        help="build only this slug (repeatable)",
    )
    parser.add_argument("--force", action="store_true", help="rebuild current records")
    parser.add_argument(
        "--dry-run", action="store_true", help="list what would happen, build nothing"
    )
    parser.add_argument(
        "--skip-large", action="store_true", help="leave out entries marked large"
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    for noisy in ("pypsa", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    options = Options(
        out=args.out.expanduser().resolve(),
        repo_root=args.repo_root.expanduser().resolve(),
        force=args.force,
        dry_run=args.dry_run,
        skip_large=args.skip_large,
    )
    manifest = load_manifest()
    if unknown := sorted(set(args.only) - set(manifest.slugs)):
        print(f"unknown slugs: {', '.join(unknown)}", file=sys.stderr)  # noqa: T201
        return 2
    entries = [e for e in manifest.records if not args.only or e.slug in args.only]
    if not options.dry_run:
        options.out.mkdir(parents=True, exist_ok=True)
    rows = [build_entry(entry, options) for entry in entries]
    print(render_table(rows))  # noqa: T201
    return 1 if any(row.status == "failed" for row in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
