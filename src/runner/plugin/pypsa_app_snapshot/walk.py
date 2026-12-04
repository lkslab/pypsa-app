"""List a workdir as snapshot rows, rehashing only what changed since the last walk."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .client import FileRow
from .guest_stat import MAX_TARGET_BYTES, guest_symlink_target
from .rules import is_excluded, matches_any

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

log = logging.getLogger(__name__)

STATE_DIR = Path(".pypsa-app") / "state"
WALK_STATE = STATE_DIR / "walk.json"
_CHUNK = 1 << 20
# The mode a link into the tier reports: the blob is shared, so it carries none.
LINK_MODE = 0o644
_LINK_ENTRY = 5


@dataclass(frozen=True)
class Walked(FileRow):
    """A row with the file its bytes are read from."""

    source: Path


def hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def tier_object(tier: Path, digest: str) -> Path:
    return tier / "objects" / digest[:2] / digest


def load_state(workdir: Path) -> tuple[int, dict[str, list[Any]]]:
    """The saved `(written_ns, entries)`, empty when absent or unreadable."""
    try:
        state = json.loads((workdir / WALK_STATE).read_text())
        return int(state["written_ns"]), dict(state["entries"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0, {}


def save_state(workdir: Path, written_ns: int, entries: dict[str, list[Any]]) -> None:
    path = workdir / WALK_STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"written_ns": written_ns, "entries": entries}))
    tmp.replace(path)


def fs_now_ns(workdir: Path) -> int:
    """The filesystem's clock, the mtime of a file written just now, as the racy cutoff
    needs its granularity."""
    state = workdir / STATE_DIR
    state.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=state, prefix=".clock-")
    os.close(fd)
    try:
        return Path(name).stat().st_mtime_ns
    finally:
        Path(name).unlink(missing_ok=True)


def _tier_digest(target: Path, objects: Path) -> str | None:
    """The hash a target `<tier>/objects/<aa>/<hash>` names, else None."""
    if target.parent.parent != objects or target.parent.name != target.name[:2]:
        return None
    return target.name


def walk(
    workdir: Path,
    tier: Path,
    *,
    hasher: Callable[[Path], str] | None = None,
    exclude: Sequence[str] = (),
) -> list[Walked]:
    """Every file of `workdir` outside the excludes, sorted by path, rehashing only
    what changed since the saved state."""
    hasher = hasher or hash_file
    started = fs_now_ns(workdir)
    written_ns, known = load_state(workdir)
    objects = Path(os.path.normpath(tier.absolute() / "objects"))
    rows: list[Walked] = []
    entries: dict[str, list[Any]] = {}

    def scan(directory: Path, prefix: str) -> None:
        with os.scandir(directory) as it:
            children = sorted(it, key=lambda e: e.name)
        for entry in children:
            rel = f"{prefix}{entry.name}"
            if is_excluded(rel) or matches_any(rel, exclude):
                continue
            raw_target = _raw_link_target(entry)
            if raw_target is not None:
                row = _link_row(
                    Path(entry.path), raw_target, rel, objects, known.get(rel)
                )
                if row is not None:
                    rows.append(row)
                    entries[rel] = [0, row.size, row.mtime_ns, row.hash, row.mode]
            elif entry.is_dir(follow_symlinks=False):
                scan(Path(entry.path), f"{rel}/")
            elif entry.is_file(follow_symlinks=False):
                st = entry.stat(follow_symlinks=False)
                cached = known.get(rel)
                if (
                    cached is not None
                    and cached[:3] == [st.st_ino, st.st_size, st.st_mtime_ns]
                    and st.st_mtime_ns < written_ns
                ):
                    digest = cached[3]
                else:
                    digest = hasher(Path(entry.path))
                entries[rel] = [st.st_ino, st.st_size, st.st_mtime_ns, digest]
                rows.append(
                    Walked(
                        rel,
                        digest,
                        st.st_size,
                        st.st_mtime_ns,
                        stat.S_IMODE(st.st_mode),
                        Path(entry.path),
                    )
                )

    scan(workdir, "")
    save_state(workdir, started, entries)
    return rows


def _raw_link_target(entry: os.DirEntry[str]) -> str | None:
    """The target text of a symlink or of a microvm guest's pseudo-symlink, else None.

    Only a file small enough to hold a target is checked for the guest-stat xattr.
    """
    if entry.is_symlink():
        return str(Path(entry.path).readlink())
    if not entry.is_file(follow_symlinks=False):
        return None
    if entry.stat(follow_symlinks=False).st_size > MAX_TARGET_BYTES:
        return None
    return guest_symlink_target(Path(entry.path))


def _link_row(
    link: Path, raw_target: str, rel: str, objects: Path, known: list[Any] | None
) -> Walked | None:
    """The row of a tier link, taking size and mode from its walk state entry `known`
    when the blob cannot show them."""
    target = Path(os.path.normpath(link.absolute().parent / raw_target))
    digest = _tier_digest(target, objects)
    if digest is None:
        log.info("skipping symlink %s: it does not point into the tier", rel)
        return None
    same = known if known is not None and known[3:4] == [digest] else None
    mode = same[4] if same is not None and len(same) == _LINK_ENTRY else LINK_MODE
    try:
        size = target.stat().st_size
    except OSError:
        if same is None:
            log.info("skipping symlink %s: its target is missing", rel)
            return None
        log.info("keeping symlink %s: its blob left the tier", rel)
        size = same[1]
    return Walked(
        rel,
        digest,
        size,
        link.lstat().st_mtime_ns,
        mode,
        target,
    )
