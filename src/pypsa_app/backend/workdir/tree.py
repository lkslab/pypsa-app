"""The visible workdir: listing, resolution and writes under the containment guard."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING, Literal, NamedTuple

from pypsa_app.backend.errors import (
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.utils.uploads import stream_to_file_with_limit
from pypsa_app.backend.utils.validation import validate_path
from pypsa_app.backend.workdir.guest_stat import (
    guest_symlink_target,
    read_guest_stat,
)
from pypsa_app.backend.workdir.layout import (
    LAYOUT_FILE,
    WorkflowLayout,
    parse_layout,
)
from pypsa_app.backend.workdir.paths import (
    WorkflowNotReadyError,
    has_workflow,
    project_dir,
    snakemake_cache_dir,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pypsa_app.backend.models import Project


class WorkdirEntry(NamedTuple):
    """One child of a listed workdir directory, keyed by its relative path."""

    name: str
    path: str
    kind: Literal["dir", "file"]
    size: int | None


def read_workflow_layout(project: Project) -> WorkflowLayout | None:
    """The checkout's ``pypsa-app.yaml`` parsed, None when it declares none.

    The file resolves through the same guard as every other workdir read, so a
    symlink out of the checkout is refused, never followed. Raises
    ``UnprocessableError`` on a malformed or unreadable file.
    """
    if not os.path.lexists(project_dir(project) / LAYOUT_FILE):
        return None
    try:
        path = resolve_workdir_file(project, LAYOUT_FILE)
    except (NotFoundError, ForbiddenError) as e:
        msg = f"{LAYOUT_FILE} must be a regular file inside the workflow"
        raise UnprocessableError(msg) from e
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except UnicodeDecodeError as e:
        msg = f"{LAYOUT_FILE} is not valid UTF-8"
        raise UnprocessableError(msg) from e
    except OSError as e:
        msg = f"{LAYOUT_FILE} cannot be read"
        raise UnprocessableError(msg) from e
    return parse_layout(text)


def _resolve_guest_target(leaf: Path, raw_target: str) -> Path:
    """Resolve a pseudo-symlink's recorded target text against its own dir.

    Pure path math. An absolute target is used as-is, a relative one is joined
    onto the pseudo-link's own parent, mirroring how a real symlink's relative
    target resolves. No existence or containment check here.
    """
    target_path = Path(raw_target)
    joined = target_path if target_path.is_absolute() else leaf.parent / target_path
    return joined.resolve()


def _is_pseudo_symlink_terminus(path: Path) -> bool:
    """Whether `path` is a target `_resolve_pseudo_symlink` may terminate at.

    Only a plain, existing regular file qualifies: a directory or a target
    that is itself a pseudo-symlink is refused instead of followed, so a
    pseudo-symlink resolves at most one hop deep. No multi-hop chains.
    """
    if not path.is_file():
        return False
    return guest_symlink_target(path) is None


def _resolve_pseudo_symlink(
    root: Path, leaf: Path, raw_target: str, *, must_exist: bool
) -> Path:
    """Resolve a guest-written pseudo-symlink at leaf to its target.

    Checked against the same two containments a real link gets, the shared
    snakemake cache or back inside root itself (re-checked for a dot-hidden
    segment, since unlike a real symlink this never gets a free
    `Path.resolve()` follow-through). A target that is itself a directory or
    another pseudo-symlink refuses the same way a dangling link does — see
    `_is_pseudo_symlink_terminus`. Anything else 404s too.
    """
    target = _resolve_guest_target(leaf, raw_target)
    cache_root = snakemake_cache_dir().resolve()
    if target.is_relative_to(cache_root):
        if must_exist and not _is_pseudo_symlink_terminus(target):
            msg = f"File not found: {leaf.name}"
            raise NotFoundError(msg)
        return target

    root_resolved = root.resolve()
    if target.is_relative_to(root_resolved):
        hidden = target.relative_to(root_resolved).parts
        if not any(part.startswith(".") for part in hidden) and (
            not must_exist or _is_pseudo_symlink_terminus(target)
        ):
            return target

    msg = f"File not found: {leaf.name}"
    raise NotFoundError(msg)


def resolve_visible(project: Project, rel_path: str, *, must_exist: bool) -> Path:
    """Resolve a key inside root, refusing escapes and dot-prefixed segments.

    The key is checked lexically (no ".." or dot-prefixed segment) and its
    parent must resolve inside root. Checking the key, not the resolved target,
    is what lets the one sanctioned symlink through: a leaf pointing into
    `snakemake_cache_dir()` returns its resolved target (not the live link, so a
    post-check symlink flip can't retarget a later open). Every other symlink is
    resolved and re-checked, so an alias resolving onto a dot segment (`.git`,
    `.pypsa-app`) is refused like a direct dot-prefixed key. A guest-written
    pseudo-symlink (a run microVM's file layer records a guest symlink as a
    regular file carrying an xattr, never a real symlink) gets the same
    treatment as the one sanctioned case, checked against both containments.
    """
    root = project_dir(project)
    candidate = root / rel_path
    if rel_path in ("", "."):
        return validate_path(candidate, base_dir=root, must_exist=must_exist)

    parts = Path(rel_path).parts
    if any(part == ".." for part in parts):
        msg = "Access denied: Path outside allowed directory"
        raise ForbiddenError(msg)
    validate_path(candidate.parent, base_dir=root, must_exist=False)
    if any(part.startswith(".") for part in parts):
        msg = f"File not found: {candidate.name}"
        raise NotFoundError(msg)

    leaf = candidate.parent.resolve() / candidate.name
    if leaf.is_symlink():
        target = leaf.resolve()
        if target.is_relative_to(snakemake_cache_dir().resolve()):
            if must_exist and not target.exists():
                msg = f"File not found: {leaf.name}"
                raise NotFoundError(msg)
            return target
    else:
        raw_target = guest_symlink_target(leaf)
        if raw_target is not None:
            return _resolve_pseudo_symlink(
                root, leaf, raw_target, must_exist=must_exist
            )

    path = validate_path(candidate, base_dir=root, must_exist=must_exist)
    hidden = path.relative_to(root.resolve()).parts
    if any(part.startswith(".") for part in hidden):
        msg = f"File not found: {path.name}"
        raise NotFoundError(msg)
    return path


def _entry_size(root: Path, child: os.DirEntry[str]) -> int:
    """A listed file's reported size, following a pseudo-symlink to its target.

    A real symlink's size comes through `child.stat()` already. A
    pseudo-symlink is a regular file to the filesystem, so its target needs
    its own lookup through the same containment `_resolve_pseudo_symlink`
    enforces, so a listing can't become a metadata oracle for a
    guest-controlled target string. Returns `0` when that containment check
    refuses, the same as a missing target.
    """
    leaf = Path(child.path)
    raw_target = guest_symlink_target(leaf)
    if raw_target is None:
        return child.stat().st_size
    try:
        target = _resolve_pseudo_symlink(root, leaf, raw_target, must_exist=True)
    except (NotFoundError, ForbiddenError, OSError):
        return 0
    try:
        return target.stat().st_size
    except OSError:
        return 0


def list_workdir(project: Project, rel_path: str = "") -> list[WorkdirEntry]:
    """The direct children of one workdir directory, dirs first.

    Dot-prefixed names stay hidden (.git, .snakemake, .pypsa-app); escapes and
    dot segments 404 as in file resolution. Children are keyed on the request
    path, not the resolved target: a `directory()` cache hit resolves outside
    root, so relative-to-root math on the target would raise.
    """
    root = project_dir(project)
    if rel_path == "" and not root.is_dir():
        return []
    target = resolve_visible(project, rel_path, must_exist=True)
    if not target.is_dir():
        msg = f"Not a directory: {target.name}"
        raise NotFoundError(msg)
    rel = Path(rel_path)
    entries = []
    with os.scandir(target) as children:
        for child in children:
            if child.name.startswith("."):
                continue
            path = (rel / child.name).as_posix()
            try:
                if child.is_dir():
                    entries.append(WorkdirEntry(child.name, path, "dir", None))
                elif child.is_file():
                    entries.append(
                        WorkdirEntry(child.name, path, "file", _entry_size(root, child))
                    )
            except OSError:
                # A live run can remove an entry between the scandir and the stat.
                continue
    entries.sort(key=lambda entry: (entry.kind != "dir", entry.name.lower()))
    return entries


def resolve_workdir_file(project: Project, rel_path: str) -> Path:
    """Resolve a key to an existing file inside the workdir."""
    return resolve_visible(project, rel_path, must_exist=True)


def write_workdir_file(
    project: Project,
    rel_path: str,
    chunks: Iterable[bytes],
    max_bytes: int,
) -> WorkdirEntry:
    """Stream chunks to a key inside the workdir, creating parent dirs.

    Needs the checkout to exist, since a write into an empty project dir would
    leave `workflow.clone_workflow` with a non-empty target it refuses to
    clone into. A key that already exists as a real or pseudo symlink is
    unlinked first, so the upload lands in a fresh file instead of writing
    through the link into the shared cache.
    """
    root = project_dir(project)
    # Key first, so an escape is refused as one whether or not a clone exists.
    resolve_visible(project, rel_path, must_exist=False)
    if not has_workflow(project):
        raise WorkflowNotReadyError
    rel = Path(rel_path)
    path = root.resolve() / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    guest_stat = read_guest_stat(path)
    is_pseudo_symlink = guest_stat is not None and stat.S_ISLNK(guest_stat.mode)
    if path.is_symlink() or is_pseudo_symlink:
        path.unlink()
    try:
        size = stream_to_file_with_limit(chunks, path, max_bytes)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return WorkdirEntry(path.name, rel.as_posix(), "file", size)


def top_level_symlinks(project: Project) -> list[str]:
    """Names of the root's direct children that are symlinks."""
    return [
        entry.name for entry in project_dir(project).iterdir() if entry.is_symlink()
    ]
