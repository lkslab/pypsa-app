"""The per-project manifest of backend-only files and the walk for store links."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field, ValidationError

from pypsa_app.backend.workdir.paths import store_dir
from runner.control import APP_DIR
from runner.mirrorfiles import MirrorEntry
from runner.plugin.pypsa_app_snapshot.rules import is_excluded

logger = logging.getLogger(__name__)

MANIFEST_FILE = "files.json"


class ManifestEntry(MirrorEntry):
    """A mirror entry with the source backend that reported it."""

    source: str


class SourceHeader(BaseModel):
    """When a source was last indexed, and by which run.

    A refresh keeps `run_id` and `indexed_at` of the last collect and records its own
    time in `refreshed_at`. A collect clears it.
    """

    run_id: str | None
    indexed_at: datetime
    refreshed_at: datetime | None = None


class Manifest(BaseModel):
    version: int = 1
    sources: dict[str, SourceHeader] = Field(default_factory=dict)
    entries: list[ManifestEntry] = Field(default_factory=list)


def _manifest_path(workdir: Path) -> Path:
    return workdir / APP_DIR / MANIFEST_FILE


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(text)
        tmp.replace(path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def read_manifest(workdir: Path) -> Manifest:
    """The manifest, empty when the file is absent or unreadable."""
    try:
        return Manifest.model_validate_json(_manifest_path(workdir).read_text())
    except FileNotFoundError:
        return Manifest()
    except (OSError, ValueError, ValidationError):
        logger.warning("Unreadable manifest under %s", workdir, exc_info=True)
        return Manifest()


def _read_strict(workdir: Path) -> Manifest:
    """The manifest for a read-modify-write: only an absent file is empty, so an
    unreadable one raises instead of being overwritten."""
    try:
        return Manifest.model_validate_json(_manifest_path(workdir).read_text())
    except FileNotFoundError:
        return Manifest()


def link_hash(path: Path) -> str | None:
    """The hash a tier link names, read from its target's file name, never hashed."""
    try:
        target = path.readlink()
    except OSError:
        return None
    if not target.is_absolute():
        target = path.parent / target
    parent = target.parent.resolve()
    return target.name if parent.is_relative_to(store_dir().resolve()) else None


def _evict_stale_links(workdir: Path, previous: Manifest, data: Manifest) -> None:
    """Remove hub tier links that hold an entry's previous hash once it changed or
    went. A bridge until #805."""
    now = {e.path: e.hash for e in data.entries}
    for entry in previous.entries:
        if entry.hash is None or now.get(entry.path) == entry.hash:
            continue
        path = workdir / entry.path
        if path.is_symlink() and link_hash(path) == entry.hash:
            with contextlib.suppress(OSError):
                path.unlink()


def _write_manifest(workdir: Path, data: Manifest, previous: Manifest) -> None:
    _write_atomic(_manifest_path(workdir), data.model_dump_json())
    _evict_stale_links(workdir, previous, data)


def replace_source(
    workdir: Path,
    source: str,
    run_id: str | None,
    entries: list[MirrorEntry],
    now: datetime,
    *,
    refresh: bool = False,
) -> None:
    """Swap one source's entries for a fresh index, new entries winning a clash.

    With `refresh` the header keeps its run id and index time and gets `refreshed_at`.
    """
    current = _read_strict(workdir)
    previous = current.model_copy(deep=True)
    new = [ManifestEntry(**e.model_dump(), source=source) for e in entries]
    taken = {e.path for e in new}
    kept = [e for e in current.entries if e.source != source and e.path not in taken]
    old = current.sources.get(source)
    if refresh and old is not None:
        header = old.model_copy(update={"refreshed_at": now})
    elif refresh:
        header = SourceHeader(run_id=None, indexed_at=now, refreshed_at=now)
    else:
        header = SourceHeader(run_id=run_id, indexed_at=now)
    current.sources[source] = header
    current.entries = [*kept, *new]
    _write_manifest(workdir, current, previous)


class _Indexer(Protocol):
    async def index(self, workdir: str, *, hash_budget: float) -> list[MirrorEntry]: ...


async def index_source(
    backend: _Indexer,
    workdir: Path,
    source: str,
    run_id: str | None,
    hash_budget: float,
    *,
    refresh: bool = False,
) -> None:
    """Index the backend's mirror and replace `source`'s manifest entries."""
    entries = await backend.index(str(workdir), hash_budget=hash_budget)
    await asyncio.to_thread(
        replace_source,
        workdir,
        source,
        run_id,
        entries,
        datetime.now(UTC),
        refresh=refresh,
    )


def apply_fetched(workdir: Path, hashes: dict[str, str], gone: list[str]) -> None:
    """Set the hash of each path in `hashes` and drop the paths in `gone`, in one write.

    A path without an entry is left alone.
    """
    current = _read_strict(workdir)
    previous = current.model_copy(deep=True)
    dropped = set(gone)
    current.entries = [e for e in current.entries if e.path not in dropped]
    for entry in current.entries:
        if entry.path in hashes:
            entry.hash = hashes[entry.path]
    _write_manifest(workdir, current, previous)


_SKIP_DIRS = frozenset({".git", ".pixi"})


def store_links(workdir: Path) -> list[str]:
    """The workdir-relative symlinks resolving under the store, sorted, skipping
    `.git`, `.pixi` and snapshot-excluded dirs."""
    root = store_dir().resolve()
    out: list[str] = []
    for here, dirs, names in os.walk(workdir):
        here_rel = Path(here).relative_to(workdir).as_posix()
        dirs[:] = [
            d
            for d in dirs
            if d not in _SKIP_DIRS
            and not is_excluded(d if here_rel == "." else f"{here_rel}/{d}")
        ]
        for name in [*names, *(d for d in dirs if Path(here, d).is_symlink())]:
            path = Path(here, name)
            try:
                if path.is_symlink() and path.resolve(strict=True).is_relative_to(root):
                    out.append(path.relative_to(workdir).as_posix())
            except OSError:
                continue
    return sorted(out)
