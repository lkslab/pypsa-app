"""The per-project manifest of backend-only files and the list of store links.

The one module that spells the layout names under the app dir for both files.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol

from pydantic import BaseModel, Field, ValidationError

from pypsa_app.backend.workdir.paths import store_dir
from runner.control import APP_DIR
from runner.mirrorfiles import MirrorEntry

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

MANIFEST_FILE = "files.json"
STORE_LINKS_FILE = "store-links.txt"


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


def _links_path(workdir: Path) -> Path:
    return workdir / APP_DIR / STORE_LINKS_FILE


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


def _write_manifest(workdir: Path, data: Manifest) -> None:
    _write_atomic(_manifest_path(workdir), data.model_dump_json())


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
    _write_manifest(workdir, current)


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
    dropped = set(gone)
    current.entries = [e for e in current.entries if e.path not in dropped]
    for entry in current.entries:
        if entry.path in hashes:
            entry.hash = hashes[entry.path]
    _write_manifest(workdir, current)


def _listed(workdir: Path, *, strict: bool = False) -> list[str]:
    try:
        text = _links_path(workdir).read_text()
    except FileNotFoundError:
        return []
    except OSError:
        if strict:
            raise
        return []
    return [line for line in text.splitlines() if line]


def record_store_links(workdir: Path, rels: list[str]) -> None:
    """Add workdir-relative store symlinks to the list, each once, in one write."""
    listed = _listed(workdir, strict=True)
    new = [rel for rel in dict.fromkeys(rels) if rel not in listed]
    if not new:
        return
    _write_atomic(_links_path(workdir), "\n".join([*listed, *new]) + "\n")


def store_links(workdir: Path) -> list[str]:
    """The listed paths that are still symlinks resolving under the store."""
    root = store_dir().resolve()
    out: list[str] = []
    for rel in _listed(workdir):
        path = workdir / rel
        try:
            if path.is_symlink() and path.resolve(strict=True).is_relative_to(root):
                out.append(rel)
        except OSError:
            continue
    return out
