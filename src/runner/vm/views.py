"""Per-project view directories over the roots the workdir links into.

A project's workdir holds absolute symlinks into the run-files store and the Snakemake
cache. A view is `<root>/.views/<key>`, hardlinks to only the objects this workdir
links to, mounted read-only at the root's own guest path so those links resolve.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from runner.control import APP_DIR
from runner.models import ViewRootStatus

if TYPE_CHECKING:
    from collections.abc import Iterator

VIEWS_DIRNAME = ".views"

# Workdir entries whose links are not the project's own.
_SKIPPED = frozenset({".snakemake", ".git", APP_DIR})


@dataclass(frozen=True)
class ViewRoot:
    """A host directory whose objects a workdir links to, `name` telling which."""

    name: Literal["store", "snakemake_cache"]
    root: Path


def view_key(cwd: Path) -> str:
    """The first 16 hex characters of the SHA-256 of the resolved workdir path."""
    return hashlib.sha256(str(cwd.resolve()).encode()).hexdigest()[:16]


def _workdir_links(cwd: Path) -> Iterator[Path]:
    """Every symlink under `cwd`, without following links, skipping `_SKIPPED`."""
    for dirpath, dirnames, filenames in os.walk(cwd, followlinks=False):
        here = Path(dirpath)
        dirnames[:] = [d for d in dirnames if d not in _SKIPPED]
        for name in (*dirnames, *filenames):
            if name not in _SKIPPED and (here / name).is_symlink():
                yield here / name


def _wanted(cwd: Path, root: Path) -> dict[Path, Path]:
    """Relative path within `root` to the real file, for everything `cwd` links to."""
    wanted: dict[Path, Path] = {}
    for link in _workdir_links(cwd):
        target = Path(os.path.realpath(link))
        if not target.exists() or not target.is_relative_to(root):
            continue
        rel = target.relative_to(root)
        if rel.parts and rel.parts[0] == VIEWS_DIRNAME:
            continue
        if target.is_dir():
            for dirpath, _, filenames in os.walk(target, followlinks=False):
                for name in filenames:
                    src = Path(dirpath) / name
                    if src.is_symlink():
                        continue
                    wanted[src.relative_to(root)] = src
        else:
            wanted[rel] = target
    return wanted


def _clear_symlinked_parents(view: Path, rel: Path) -> None:
    """Unlink any symlink among the directories between `view` and `rel`'s file."""
    here = view
    for part in rel.parts[:-1]:
        here = here / part
        if here.is_symlink():
            here.unlink()
        if not here.exists():
            return


def _sync(view: Path, wanted: dict[Path, Path]) -> None:
    """Make `view` hold exactly the hardlinks `wanted` names.

    The view is writable by a run, so nothing here follows a link inside it: planted
    symlinks are unlinked, never written through, and pruned.
    """
    for rel, src in wanted.items():
        _clear_symlinked_parents(view, rel)
        dst = view / rel
        if not dst.is_symlink() and dst.exists() and dst.samefile(src):
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.unlink(missing_ok=True)
        os.link(src, dst)
    for dirpath, dirnames, filenames in os.walk(view, topdown=False):
        here = Path(dirpath)
        for name in filenames:
            if (here / name).relative_to(view) not in wanted:
                (here / name).unlink()
        for name in dirnames:
            if (here / name).is_symlink():
                (here / name).unlink()
        if here != view and not any(here.iterdir()):
            here.rmdir()


@contextlib.contextmanager
def _view_lock(path: Path) -> Iterator[None]:
    with path.open("a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def build_views(cwd: Path, roots: list[ViewRoot]) -> dict[Path, Path]:
    """Build each root's view for `cwd`, returning root to view directory.

    A dangling or out-of-root link adds nothing, and entries no longer linked are
    removed. Blocking, so a caller on an event loop runs it in a thread.
    """
    key = view_key(cwd)
    views: dict[Path, Path] = {}
    for entry in roots:
        root = entry.root.resolve()
        base = root / VIEWS_DIRNAME
        view = base / key
        view.mkdir(parents=True, exist_ok=True)
        with _view_lock(base / f"{key}.lock"):
            _sync(view, _wanted(cwd, root))
        views[entry.root] = view
    return views


def _check_root(entry: ViewRoot) -> ViewRootStatus:
    """Confirm `entry.root` is a directory this host can hardlink into."""
    path = str(entry.root)
    if not entry.root.is_dir():
        return ViewRootStatus(
            name=entry.name, path=path, ok=False, detail="not a directory"
        )
    base = entry.root / VIEWS_DIRNAME
    probe = base / f".probe-{os.getpid()}"
    link = base / f".probe-{os.getpid()}.link"
    try:
        base.mkdir(exist_ok=True)
        probe.touch()
        os.link(probe, link)
    except OSError as exc:
        detail = f"cannot hardlink under {VIEWS_DIRNAME}: {exc}"
        return ViewRootStatus(name=entry.name, path=path, ok=False, detail=detail)
    finally:
        probe.unlink(missing_ok=True)
        link.unlink(missing_ok=True)
    return ViewRootStatus(name=entry.name, path=path, ok=True)


def check_view_roots(roots: list[ViewRoot]) -> list[ViewRootStatus]:
    """Check each root exists and takes a hardlink under `.views/`, probes removed."""
    return [_check_root(entry) for entry in roots]
