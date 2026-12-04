"""The visible workdir: listing, resolution and writes under the containment guard."""

from __future__ import annotations

import os
import stat
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Literal, NamedTuple

from pypsa_app.backend.errors import (
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.utils.uploads import stream_to_file_with_limit
from pypsa_app.backend.utils.validation import validate_path
from pypsa_app.backend.workdir.layout import (
    LAYOUT_FILE,
    WorkflowLayout,
    parse_layout,
)
from pypsa_app.backend.workdir.paths import (
    WorkflowNotReadyError,
    has_workflow,
    local_store,
    project_dir,
    snakemake_cache_dir,
    store_dir,
)
from runner.plugin.pypsa_app_snapshot.guest_stat import (
    guest_symlink_target,
    read_guest_stat,
)
from runner.plugin.pypsa_app_snapshot.walk import load_state
from runner.sitetier import tier_root

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from pypsa_app.backend.models import Project


class WorkdirEntry(NamedTuple):
    """One child of a listed workdir directory, keyed by its relative path."""

    name: str
    path: str
    kind: Literal["dir", "file"]
    size: int | None


class FileChangedError(OSError):
    """The file at a checked path changed identity before it could be opened."""


def open_verified(resolved: Path) -> BinaryIO:
    """Open a resolved path for reading, refusing a symlink swapped in after the check.

    Compares the lstat and fstat inodes around an `O_NOFOLLOW` open.
    """
    st = resolved.lstat()
    if not stat.S_ISREG(st.st_mode):
        msg = "not a regular file"
        raise FileChangedError(msg)
    fd = os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        opened = os.fstat(fd)
    except BaseException:
        os.close(fd)
        raise
    if (opened.st_dev, opened.st_ino) != (st.st_dev, st.st_ino):
        os.close(fd)
        msg = "the file changed while being opened"
        raise FileChangedError(msg)
    return os.fdopen(fd, "rb")


def read_workflow_layout(project: Project) -> WorkflowLayout | None:
    """The checkout's ``workdir-layout.yaml`` parsed, None when it declares none, else
    `UnprocessableError` on a bad file."""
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


def _is_link_root(target: Path) -> bool:
    """Whether `target` is under the snakemake cache or the content store."""
    return target.is_relative_to(snakemake_cache_dir().resolve()) or (
        target.is_relative_to(store_dir().resolve())
    )


def _tier_blob_digest(target: Path) -> str | None:
    """The digest of `target` when it sits under the hub tier's `objects/`."""
    objects = (Path(tier_root(str(store_dir()))) / "objects").resolve()
    return target.name if target.parent.parent == objects else None


_tier_fetcher: Callable[[str, int | None], Path] | None = None


def register_tier_fetcher(fetch: Callable[[str, int | None], Path]) -> None:
    """Install the function that downloads a missing tier blob, set by the service
    layer, which this package may not import."""
    global _tier_fetcher  # noqa: PLW0603
    _tier_fetcher = fetch


def is_lazy_link(target: Path) -> bool:
    """Whether `target` is a blob of the hub tier that is not fetched yet."""
    return not target.exists() and _tier_blob_digest(target) is not None


def visible_stat(project: Project, rel_path: str, target: Path) -> tuple[int, int]:
    """The (size, mtime_ns) of a resolved file, from the walk state for a lazy blob."""
    try:
        st = target.stat()
    except FileNotFoundError:
        if not is_lazy_link(target):
            raise
        entry = load_state(project_dir(project))[1].get(rel_path)
        if entry is None:
            raise
        return entry[1], entry[2]
    return st.st_size, st.st_mtime_ns


def _fetch_if_lazy(target: Path) -> None:
    """Fetch a missing tier blob from the shared store when a fetcher is installed."""
    digest = _tier_blob_digest(target)
    if digest is not None and _tier_fetcher is not None:
        _tier_fetcher(digest, None)


def _resolve_guest_target(leaf: Path, raw_target: str) -> Path:
    """Resolve a pseudo-symlink's target text against its own dir. Pure path math."""
    target_path = Path(raw_target)
    joined = target_path if target_path.is_absolute() else leaf.parent / target_path
    return joined.resolve()


def _is_pseudo_symlink_terminus(path: Path) -> bool:
    """Whether `path` is a plain existing file, so a pseudo-symlink resolves at most one
    hop."""
    if not path.is_file():
        return False
    return guest_symlink_target(path) is None


def _resolve_pseudo_symlink(
    root: Path, leaf: Path, raw_target: str, *, must_exist: bool
) -> Path:
    """Resolve a guest-written pseudo-symlink at leaf to its target, under the same
    containments as a real link."""
    target = _resolve_guest_target(leaf, raw_target)
    if _is_link_root(target):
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


def resolve_visible(
    project: Project, rel_path: str, *, must_exist: bool, fetch: bool = True
) -> Path:
    """Resolve a key inside root, refusing escapes and dot-prefixed segments.

    The sanctioned symlinks, a leaf into `snakemake_cache_dir()` or `store_dir()`,
    return their resolved target so a later symlink flip cannot retarget an open.
    Every other symlink is re-checked for dot segments.

    A link to a tier blob not fetched yet is downloaded first, since the caller reads
    the bytes. With `fetch=False` it counts as existing and returns the dangling
    target, for callers that need only existence, size, mtime or the digest.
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
    target = leaf.resolve()
    if target != leaf:
        if _is_link_root(target):
            if must_exist and fetch and not target.exists():
                _fetch_if_lazy(target)
            if must_exist and not target.exists() and not is_lazy_link(target):
                msg = f"File not found: {leaf.name}"
                raise NotFoundError(msg)
            return target
        path = validate_path(target, base_dir=root, must_exist=must_exist)
    else:
        raw_target = guest_symlink_target(leaf)
        if raw_target is not None:
            return _resolve_pseudo_symlink(
                root, leaf, raw_target, must_exist=must_exist
            )
        # No second resolve, it would follow a store link a concurrent fill placed.
        path = leaf
        if must_exist and not path.exists():
            msg = f"File not found: {path.name}"
            raise NotFoundError(msg)

    hidden = path.relative_to(root.resolve()).parts
    if any(part.startswith(".") for part in hidden):
        msg = f"File not found: {path.name}"
        raise NotFoundError(msg)
    return path


def _entry_size(root: Path, child: os.DirEntry[str]) -> int:
    """A listed file's apparent size, following a pseudo-symlink through the same
    containment.

    Returns `0` when containment refuses, so a listing is no metadata oracle.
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


def dangling_tier_link(leaf: Path) -> bool:
    """Whether `leaf` is a link to a blob of the hub tier that is not fetched yet."""
    return _tier_blob_digest(leaf.resolve()) is not None


def list_workdir(project: Project, rel_path: str = "") -> list[WorkdirEntry]:
    """The direct children of one workdir directory, dirs first, with dot-prefixed names
    hidden.

    Children are keyed on the request path, since a `directory()` cache hit resolves
    outside root.
    """
    root = project_dir(project)
    if rel_path == "" and not root.is_dir():
        return []
    target = resolve_visible(project, rel_path, must_exist=True, fetch=False)
    if not target.is_dir():
        msg = f"Not a directory: {target.name}"
        raise NotFoundError(msg)
    rel = Path(rel_path)
    entries = []
    state: dict[str, list[Any]] | None = None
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
                elif child.is_symlink() and dangling_tier_link(Path(child.path)):
                    if state is None:
                        state = load_state(root)[1]
                    entry = state.get(path)
                    size = entry[1] if entry else None
                    entries.append(WorkdirEntry(child.name, path, "file", size))
            except OSError:
                # A live run can remove an entry between the scandir and the stat.
                continue
    entries.sort(key=lambda entry: (entry.kind != "dir", entry.name.lower()))
    return entries


def walk_visible(
    project: Project, rel_dir: str, *, fetch: bool = True
) -> list[tuple[str, Path]]:
    """The visible files beneath a workdir directory, as (path relative to it, target).

    A lazy tier blob is downloaded, for the archive that reads it; with `fetch=False`
    it is kept as its dangling target.

    Follows the sanctioned links into the cache and the store, skips dot segments and
    anything containment refuses, and visits each real directory once.
    """
    out: list[tuple[str, Path]] = []
    seen: set[Path] = set()

    def walk(rel: str) -> None:
        try:
            real = resolve_visible(project, rel, must_exist=True, fetch=False)
        except (NotFoundError, ForbiddenError, FileNotFoundError):
            return
        if real in seen:
            return
        seen.add(real)
        try:
            children = list_workdir(project, rel)
        except (NotFoundError, ForbiddenError, FileNotFoundError):
            return
        for child in children:
            if child.kind == "dir":
                walk(child.path)
                continue
            try:
                target = resolve_visible(
                    project, child.path, must_exist=True, fetch=fetch
                )
            except (NotFoundError, ForbiddenError, FileNotFoundError):
                continue
            if target.is_file() or is_lazy_link(target):
                out.append(
                    (Path(child.path).relative_to(rel_dir or ".").as_posix(), target)
                )

    walk(rel_dir)
    return out


def resolve_workdir_file(
    project: Project, rel_path: str, *, fetch: bool = True
) -> Path:
    """Resolve a key to an existing file inside the workdir, fetching a lazy blob unless
    `fetch` is False."""
    return resolve_visible(project, rel_path, must_exist=True, fetch=fetch)


def open_workdir_file(project: Project, rel_path: str) -> BinaryIO:
    """Open an existing visible workdir file for reading, refusing a swapped-in link."""
    return open_verified(resolve_visible(project, rel_path, must_exist=True))


def write_workdir_file(
    project: Project,
    rel_path: str,
    chunks: Iterable[bytes],
    max_bytes: int,
    *,
    tiered: bool = False,
) -> WorkdirEntry:
    """Stream chunks to a key inside the workdir, or with `tiered` into the local tier.

    An existing symlink key is replaced, so a write never goes through it into
    the cache.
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
    if tiered:
        size = _write_into_tier(path, chunks, max_bytes)
        return WorkdirEntry(path.name, rel.as_posix(), "file", size)
    if path.is_symlink() or is_pseudo_symlink:
        path.unlink()
    try:
        size = stream_to_file_with_limit(chunks, path, max_bytes)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return WorkdirEntry(path.name, rel.as_posix(), "file", size)


def _write_into_tier(path: Path, chunks: Iterable[bytes], max_bytes: int) -> int:
    """Stream into the local tier and point `path` at the object."""
    tier = local_store()
    scratch = tier.tmp_dir()
    scratch.mkdir(parents=True, exist_ok=True)
    staged = scratch / f"upload-{uuid.uuid4().hex}"
    try:
        size = stream_to_file_with_limit(chunks, staged, max_bytes)
        digest = tier.put(staged, move=True, expect=None)
    finally:
        staged.unlink(missing_ok=True)
    link = path.with_name(f".{path.name}.{uuid.uuid4().hex}.lnk")
    link.symlink_to(tier.local_path(digest).resolve())
    try:
        link.replace(path)
    except OSError:
        link.unlink(missing_ok=True)
        raise
    return size


def top_level_symlinks(project: Project) -> list[str]:
    """Names of the root's direct children that are symlinks."""
    return [
        entry.name for entry in project_dir(project).iterdir() if entry.is_symlink()
    ]
