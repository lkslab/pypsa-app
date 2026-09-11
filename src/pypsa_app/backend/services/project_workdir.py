"""Project workdir store, the one module that owns workdir paths.

The workdir is the workflow git checkout itself, with repo content at the root
and app-owned state under a git-excluded `.pypsa-app/` inside it. A provisioned
project's workdir sits under `projects_path/{id}`. A registered one *is* the
directory the user handed us, carried on `Project.path`. Callers hand in a
project plus a workdir-relative key and get resolution, listing, writes, and
promotion of run outputs into Network rows. Nothing else in pypsa-app may touch
workdir paths.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal, NamedTuple

from pypsa_app.backend.errors import DomainError, UnsupportedSourceError
from pypsa_app.backend.services.network_import import (
    check_source_suffix,
    import_network_file,
)
from pypsa_app.backend.services.uploads import make_temp_path, stream_to_file_with_limit
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.validation import InvalidPathError, validate_path
from snakedispatch.control import APP_DIR

if TYPE_CHECKING:
    import uuid
    from collections.abc import Iterable

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Network, Project, Run, User

logger = logging.getLogger(__name__)


class WorkdirEntry(NamedTuple):
    """One child of a listed workdir directory, keyed by its relative path."""

    name: str
    path: str
    kind: Literal["dir", "file"]
    size: int | None


class WorkspaceNotReadyError(DomainError):
    """A write needs the workflow checkout, which is not materialized yet."""

    status_code = 409


def project_dir(project: Project) -> Path:
    """The workdir root for a project. Pure path math, no I/O.

    A registered project resolves to its own directory, a provisioned one to the
    id-keyed dir under projects_path.
    """
    if project.path is not None:
        return Path(project.path)
    return settings.projects_path / str(project.id)


def under_projects_root(path: Path) -> bool:
    """True when the resolved path sits inside the provisioned-projects root."""
    return path.resolve().is_relative_to(settings.projects_path.resolve())


SNAKEMAKE_CACHE_DIR = ".snakemake-cache"


def snakemake_cache_dir() -> Path:
    """The app-wide snakemake cache root, not created by this call.

    A dot-prefixed sibling of the projects root's id-keyed dirs, so it can
    never collide with a provisioned project (those are UUIDs) and, sitting
    outside every workdir, never shows up in a listing.
    """
    return settings.projects_path / SNAKEMAKE_CACHE_DIR


def has_workflow_clone(project: Project) -> bool:
    """True when the workdir has been materialized as a workflow checkout."""
    return (project_dir(project) / ".git").exists()


# The exclude line, directory-anchored so it never matches a file.
_EXCLUDE_LINE = f"{APP_DIR}/"


def exclude_app_dir(path: Path, *, best_effort: bool = False) -> None:
    """Keep `.pypsa-app/` out of the checkout's git status at `path`. Idempotent.

    `.git/info/exclude` rather than `.gitignore`, because the ignore file is the
    checkout's own tracked content and this is the app's business alone. The one
    shared write path for a fresh clone (`workspace.clone_workspace`), a
    registered directory (`project_registry.register_project_dir`), and a run's
    prepared workdir (`run_local._prepare_workdir`).

    best_effort swallows a write failure (logged instead) rather than raising:
    for a registered directory a read-only `.git` costs the user a dirty status
    line, not a failed registration or run.
    """
    info = path / ".git" / "info"
    exclude = info / "exclude"
    try:
        current = exclude.read_text() if exclude.exists() else ""
        if _EXCLUDE_LINE in [line.strip() for line in current.splitlines()]:
            return
        info.mkdir(parents=True, exist_ok=True)
        separator = "" if current == "" or current.endswith("\n") else "\n"
        with exclude.open("a") as handle:
            handle.write(f"{separator}{_EXCLUDE_LINE}\n")
    except OSError:
        if not best_effort:
            raise
        logger.warning("Could not write %s", exclude, exc_info=True)


def app_dir(project: Project) -> Path:
    """The app-owned dir inside the checkout. Pure path math, no I/O."""
    return project_dir(project) / APP_DIR


def snkmt_db_path(project: Project) -> Path:
    """The snkmt database the project's latest local run logs into."""
    return app_dir(project) / "snkmt.db"


def ensure_app_dir(project: Project) -> Path:
    """Create the app-owned dir with its identity file and return it.

    For a provisioned project this only ever runs once a checkout exists, since
    creating it earlier would leave a non-empty non-git directory that
    `workspace.clone_workspace` refuses to clone into.
    """
    path = app_dir(project)
    path.mkdir(parents=True, exist_ok=True)
    identity = path / "project.json"
    if not identity.exists():
        identity.write_text(json.dumps({"project_id": str(project.id)}))
    return path


def session_dir(project: Project, session_id: uuid.UUID) -> Path:
    """An agent session's dir under the app-owned tree. Pure path math, no I/O."""
    return app_dir(project) / "sessions" / str(session_id)


def ensure_session_dir(project: Project, session_id: uuid.UUID) -> Path:
    """Create a session's dir and return it.

    A provisioned project needs its workflow checkout first, same as
    `ensure_app_dir`: creating the tree earlier would leave
    `workspace.clone_workspace` a non-empty target it refuses to clone into.
    A registered directory has no such clone step, so it is never gated on one.
    """
    if project.path is None and not has_workflow_clone(project):
        msg = "workspace not ready"
        raise WorkspaceNotReadyError(msg)
    ensure_app_dir(project)
    path = session_dir(project, session_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


SESSION_RUNS_DIR = "runs"


def bundle_run_reldir(session_id: uuid.UUID, index: int) -> str:
    """The workdir-relative dir a bundle run's folded config writes to."""
    return f"{APP_DIR}/sessions/{session_id}/{SESSION_RUNS_DIR}/{index}"


def bundle_run_dir(project: Project, session_id: uuid.UUID, index: int) -> Path:
    """Create and return one bundle run's dir under its session.

    Gated on the checkout the same way `ensure_session_dir` is.
    """
    sdir = ensure_session_dir(project, session_id)
    path = sdir / SESSION_RUNS_DIR / str(index)
    path.mkdir(parents=True, exist_ok=True)
    return path


def next_bundle_run_index(project: Project, session_id: uuid.UUID) -> int:
    """The next free bundle run index for a session, 1 when none exist yet,
    else the highest existing numeric dir name plus 1.
    """
    runs_dir = session_dir(project, session_id) / SESSION_RUNS_DIR
    if not runs_dir.is_dir():
        return 1
    indices = [
        int(p.name) for p in runs_dir.iterdir() if p.is_dir() and p.name.isdigit()
    ]
    return max(indices, default=0) + 1


BASELINES_DIR = "baselines"

# Shaped like baseline_profile.VARIANT_RE, kept as its own copy rather than an
# import: this module owns workdir path safety on its own terms, not on
# whatever a caller upstream already checked.
_BASELINE_VARIANT_RE = re.compile(r"^config(\.[a-z0-9]+)?\.yaml$")


def baseline_config_relpath(variant: str) -> str:
    """The workdir-relative path a baseline variant overlay writes to."""
    return f"{APP_DIR}/{BASELINES_DIR}/{variant}"


def _validate_variant_name(variant: str) -> None:
    """Refuse a variant that isn't a plain config file name.

    No separators, no `..`: a variant rides straight into a path under the
    app-owned tree, so this is the escape guard for it.
    """
    if not _BASELINE_VARIANT_RE.match(variant):
        raise InvalidPathError(422, f"invalid baseline variant name: {variant}")


def write_baseline_config(project: Project, variant: str, text: str) -> str:
    """Write a baseline config overlay under the app-owned tree.

    Gated on the checkout the same way `ensure_session_dir` is: a provisioned
    project needs its clone first, a registered directory never does.
    """
    _validate_variant_name(variant)
    if project.path is None and not has_workflow_clone(project):
        msg = "workspace not ready"
        raise WorkspaceNotReadyError(msg)
    path = ensure_app_dir(project) / BASELINES_DIR / variant
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return baseline_config_relpath(variant)


def read_baseline_config(project: Project, variant: str) -> str:
    """Read a baseline variant overlay back from the app-owned tree.

    The app dir is dot-hidden from `resolve_workdir_file`, which is for the
    visible repo tree, so a baseline overlay needs its own read path here.
    """
    _validate_variant_name(variant)
    return (app_dir(project) / BASELINES_DIR / variant).read_text()


def delete_project_dir(project: Project) -> None:
    """Remove the workdir tree, tolerating one that never existed.

    A registered directory belongs to the user, so deleting the project forgets
    it rather than touching anything inside it.
    """
    if project.path is not None:
        return
    shutil.rmtree(project_dir(project), ignore_errors=True)


def _resolve_visible(root: Path, rel_path: str, *, must_exist: bool) -> Path:
    """Resolve a key inside root, refusing escapes and dot-prefixed segments.

    Validates the key lexically first. The parent directory resolved must sit
    inside the resolved root, and no segment of the given key (not of a
    resolved target) may be ".." or dot-prefixed. Checking the key rather than
    the resolved path is what lets the one sanctioned symlink target, the
    snakemake cache, through at all. Its resolved target sits under a
    dot-prefixed directory, which would otherwise 404 every cache hit. A leaf
    that is a symlink whose target resolves under `snakemake_cache_dir()`
    returns that resolved target - never the still-live link, so a later
    open can't be retargeted by flipping the symlink after this check has
    run. Every other symlink is resolved fully and re-checked. Escaping root
    is refused like any other path outside it, and - since the lexical key
    check above only catches a dot segment in the key itself - a symlink
    whose *resolved* path carries a dot segment (an alias into `.git` or
    `.pypsa-app` committed inside the workflow repo) is refused the same way
    a direct dot-prefixed key is.
    """
    candidate = root / rel_path
    if rel_path in ("", "."):
        return validate_path(candidate, base_dir=root, must_exist=must_exist)

    parts = Path(rel_path).parts
    if any(part == ".." for part in parts):
        raise InvalidPathError(403, "Access denied: Path outside allowed directory")
    validate_path(candidate.parent, base_dir=root, must_exist=False)
    if any(part.startswith(".") for part in parts):
        raise InvalidPathError(404, f"File not found: {candidate.name}")

    leaf = candidate.parent.resolve() / candidate.name
    if leaf.is_symlink():
        target = leaf.resolve()
        if target.is_relative_to(snakemake_cache_dir().resolve()):
            if must_exist and not target.exists():
                raise InvalidPathError(404, f"File not found: {leaf.name}")
            return target

    path = validate_path(candidate, base_dir=root, must_exist=must_exist)
    hidden = path.relative_to(root.resolve()).parts
    if any(part.startswith(".") for part in hidden):
        raise InvalidPathError(404, f"File not found: {path.name}")
    return path


def list_workdir(project: Project, rel_path: str = "") -> list[WorkdirEntry]:
    """The direct children of one workdir directory, dirs first.

    Dot-prefixed names stay hidden, which keeps .git, .snakemake and .pypsa-app
    out of the listing. Escapes and dot segments 404 exactly like file
    resolution, and symlinks are reported by what they point at. Children are
    keyed on the request path, not on the resolved target. A `directory()`
    cache hit resolves outside root entirely, so relative-to-root math on the
    target itself would raise instead of listing.
    """
    root = project_dir(project)
    if rel_path == "" and not root.is_dir():
        return []
    target = _resolve_visible(root, rel_path, must_exist=True)
    if not target.is_dir():
        raise InvalidPathError(404, f"Not a directory: {target.name}")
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
                    size = child.stat().st_size
                    entries.append(WorkdirEntry(child.name, path, "file", size))
            except OSError:
                # A live run can remove an entry between the scandir and the stat.
                continue
    entries.sort(key=lambda entry: (entry.kind != "dir", entry.name.lower()))
    return entries


def resolve_workdir_file(project: Project, rel_path: str) -> Path:
    """Resolve a key to an existing file inside the workdir."""
    return _resolve_visible(project_dir(project), rel_path, must_exist=True)


def write_workdir_file(
    project: Project, rel_path: str, chunks: Iterable[bytes], max_bytes: int
) -> WorkdirEntry:
    """Stream chunks to a key inside the workdir, creating parent dirs.

    Needs the checkout to exist, since a write into an empty project dir would
    leave `workspace.clone_workspace` with a non-empty target it refuses to
    clone into. A key that already exists as a symlink - into the cache or
    anywhere else inside the workdir - is unlinked first, so the upload always
    lands in a fresh regular file at the key instead of writing through the
    link.
    """
    root = project_dir(project)
    # Key first, so an escape is refused as one whether or not a clone exists.
    _resolve_visible(root, rel_path, must_exist=False)
    if not has_workflow_clone(project):
        msg = "workspace not ready"
        raise WorkspaceNotReadyError(msg)
    rel = Path(rel_path)
    path = root.resolve() / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        path.unlink()
    try:
        size = stream_to_file_with_limit(chunks, path, max_bytes)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return WorkdirEntry(path.name, rel.as_posix(), "file", size)


def promote_network(
    db: Session, project: Project, rel_path: str, user: User, run: Run | None = None
) -> Network:
    """Promote a workdir network file into a Network row owned by the project.

    Copies the source into a temp path and imports that copy, so the source
    file is never touched. Every promotion is its own network, including a
    second promotion of the same output. The display name comes from the
    request key, not from `source.name`. A cache hit resolves to the cache's
    own opaque blob name, which carries neither the caller's suffix nor a
    meaningful filename.
    """
    source = resolve_workdir_file(project, rel_path)
    display_name = PurePosixPath(rel_path).name
    try:
        suffix = check_source_suffix(display_name)
    except UnsupportedSourceError as exc:
        msg = f"{exc}, got: {rel_path}"
        raise UnsupportedSourceError(msg) from exc
    tmp = make_temp_path(user.id, suffix)
    shutil.copy(source, tmp)
    try:
        return import_network_file(
            tmp,
            original_filename=display_name,
            user_id=user.id,
            db=db,
            source_run_id=run.id if run else None,
            source_path=rel_path,
            project_id=project.id,
            dest_dir=ensure_app_dir(project) / "networks",
        )
    finally:
        tmp.unlink(missing_ok=True)
