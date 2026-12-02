"""Rebuild a workdir from a snapshot, linking blobs into a shared tier."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import gitbundle
from .client import StoreError
from .rules import OLD_MTIME_NS, is_copied, is_excluded
from .walk import fs_now_ns, hash_file, save_state, tier_object

if TYPE_CHECKING:
    from collections.abc import Callable

    from .client import FileRow, Snapshot, SnapshotStore

_DEFAULT_MODE = 0o644


@dataclass(frozen=True)
class Materialised:
    linked: int
    copied: int
    fetched: int


def _fetch_blob(
    store: SnapshotStore, tier: Path, digest: str, size: int | None
) -> None:
    """Download a blob into the tier, verified whole, stamped `OLD_MTIME_NS`."""
    dest = tier_object(tier, digest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=dest.parent, prefix=".fetch-")
    os.close(fd)
    tmp = Path(name)
    try:
        store.fetch(digest, tmp)
        if (size is not None and tmp.stat().st_size != size) or hash_file(
            tmp
        ) != digest:
            msg = f"blob {digest} did not match its hash"
            raise StoreError(msg)
        tmp.chmod(0o444)
        os.utime(tmp, ns=(OLD_MTIME_NS, OLD_MTIME_NS))
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)


def _fetch_missing(
    store: SnapshotStore,
    tier: Path,
    blobs: dict[str, int | None],
    progress: Callable[[int, int], None] | None,
    jobs: int,
) -> int:
    missing = {d: n for d, n in blobs.items() if not tier_object(tier, d).exists()}
    done = 0
    if progress:
        progress(0, len(missing))
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        futures = [
            pool.submit(_fetch_blob, store, tier, d, n) for d, n in missing.items()
        ]
        for future in as_completed(futures):
            future.result()
            done += 1
            if progress:
                progress(done, len(missing))
    return len(missing)


def _remove_stale(workdir: Path, keep: set[str]) -> None:
    def scan(directory: Path, prefix: str) -> bool:
        """Whether `directory` still holds something."""
        holds = False
        with os.scandir(directory) as it:
            children = sorted(it, key=lambda e: e.name)
        for entry in children:
            rel = f"{prefix}{entry.name}"
            if is_excluded(rel):
                holds = True
            elif entry.is_dir(follow_symlinks=False):
                if scan(Path(entry.path), f"{rel}/"):
                    holds = True
                else:
                    Path(entry.path).rmdir()
            elif rel in keep:
                holds = True
            else:
                Path(entry.path).unlink()
        return holds

    scan(workdir, "")


def _place(row: FileRow, workdir: Path, tier: Path, *, copy: bool) -> None:
    dest = workdir / row.path
    if dest.is_symlink() or dest.is_file():
        dest.unlink()
    elif dest.is_dir():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    blob = tier_object(tier, row.hash)
    if copy:
        shutil.copyfile(blob, dest)
        dest.chmod(row.mode if row.mode is not None else _DEFAULT_MODE)
        if row.mtime_ns is not None:
            os.utime(dest, ns=(row.mtime_ns, row.mtime_ns))
        return
    dest.symlink_to(blob.absolute())
    if row.mtime_ns is not None:
        os.utime(dest, ns=(row.mtime_ns, row.mtime_ns), follow_symlinks=False)


def materialise(
    snapshot: Snapshot,
    workdir: Path,
    tier: Path,
    store: SnapshotStore,
    *,
    progress: Callable[[int, int], None] | None = None,
    jobs: int = 8,
) -> Materialised:
    """Make `workdir` hold exactly the snapshot's files and git state."""
    workdir.mkdir(parents=True, exist_ok=True)
    started = fs_now_ns(workdir)
    header = snapshot.header
    blobs: dict[str, int | None] = {f.hash: f.size for f in snapshot.files}
    tracked: set[str] = set()
    if header.bundle_hash:
        blobs.setdefault(header.bundle_hash, None)
    fetched = _fetch_missing(store, tier, blobs, progress, jobs)
    if header.bundle_hash:
        tracked = gitbundle.restore(
            workdir,
            tier_object(tier, header.bundle_hash),
            header.origin_url,
            header.pinned_ref,
        )

    _remove_stale(workdir, {f.path for f in snapshot.files})
    linked = copied = 0
    entries: dict[str, list[Any]] = {}
    for row in snapshot.files:
        copy = is_copied(row.path, tracked) or bool((row.mode or 0) & 0o111)
        _place(row, workdir, tier, copy=copy)
        if copy:
            copied += 1
            st = (workdir / row.path).stat()
            entries[row.path] = [st.st_ino, st.st_size, st.st_mtime_ns, row.hash]
        else:
            linked += 1
            mtime = (workdir / row.path).lstat().st_mtime_ns
            entries[row.path] = [0, row.size, mtime, row.hash, row.mode]
    save_state(workdir, started, entries)
    marker = workdir / ".pypsa-app" / "state" / "snapshot.json"
    tmp = marker.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": header.version}))
    tmp.replace(marker)
    return Materialised(linked, copied, fetched)
