"""Project workdir store, the one module that owns workdir paths.

Every path decision for a project's workdir lives here. Callers hand in a
project id plus a workdir-relative key and get resolution, listing, writes,
and promotion of run outputs into Network rows. Nothing else in pypsa-app
may touch workdir paths.
"""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING, NamedTuple

from pypsa_app.backend.services.network import (
    import_network_file,
    make_temp_path,
    stream_to_file_with_limit,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.validation import InvalidPathError, validate_path

if TYPE_CHECKING:
    import uuid
    from collections.abc import Iterable
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, Run, User
    from pypsa_app.backend.services.network import ImportedNetwork


class WorkdirEntry(NamedTuple):
    """One file in a workdir listing, keyed by its workdir-relative path."""

    path: str
    size: int


def project_dir(project_id: uuid.UUID) -> Path:
    """The workdir root for a project. Pure path math, no I/O."""
    return settings.projects_path / str(project_id)


def app_private_dir(project_id: uuid.UUID) -> Path:
    """Where the app keeps its own per-project files, hidden from the listing.

    Dot-prefixed, so ``list_workdir`` and the workflow clone's git both ignore
    it and a user never sees run bookkeeping as workdir content.
    """
    return project_dir(project_id) / ".pypsa-app"


def snkmt_db_path(project_id: uuid.UUID) -> Path:
    """The snkmt database the project's latest local run logs into."""
    return app_private_dir(project_id) / "snkmt.db"


def ensure_project_dirs(project_id: uuid.UUID) -> Path:
    """Create the workdir with its data/ and networks/ subdirs."""
    root = project_dir(project_id)
    for sub in ("data", "networks"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def delete_project_dir(project_id: uuid.UUID) -> None:
    """Remove the workdir tree, tolerating one that never existed."""
    shutil.rmtree(project_dir(project_id), ignore_errors=True)


def _resolve_visible(root: Path, rel_path: str, *, must_exist: bool) -> Path:
    """Resolve a key inside root, refusing escapes and dot-prefixed segments.

    Dot-prefixed segments are checked on the resolved path, so traversal
    tricks like data/../.git cannot sneak past the listing's hiding rule.
    """
    path = validate_path(root / rel_path, base_dir=root, must_exist=must_exist)
    rel = path.relative_to(root.resolve())
    if any(part.startswith(".") for part in rel.parts):
        raise InvalidPathError(404, f"File not found: {path.name}")
    return path


def list_workdir(project_id: uuid.UUID) -> list[WorkdirEntry]:
    """All files in the workdir as sorted relative POSIX paths with sizes.

    Any dot-prefixed segment hides the file, which keeps .git and .snakemake
    out of the listing.
    """
    root = project_dir(project_id)
    if not root.is_dir():
        return []
    entries = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part.startswith(".") for part in rel.parts):
            continue
        entries.append(WorkdirEntry(rel.as_posix(), path.stat().st_size))
    return sorted(entries, key=lambda entry: entry.path)


def resolve_workdir_file(project_id: uuid.UUID, rel_path: str) -> Path:
    """Resolve a key to an existing file inside the workdir."""
    return _resolve_visible(project_dir(project_id), rel_path, must_exist=True)


def write_workdir_file(
    project_id: uuid.UUID, rel_path: str, chunks: Iterable[bytes], max_bytes: int
) -> WorkdirEntry:
    """Stream chunks to a key inside the workdir, creating parent dirs.

    Refuses keys under networks/, which the app manages through promotion.
    """
    root = project_dir(project_id)
    path = _resolve_visible(root, rel_path, must_exist=False)
    rel = path.relative_to(root.resolve())
    if rel.parts and rel.parts[0] == "networks":
        msg = "networks/ is app-managed, promote networks instead"
        raise ValueError(msg)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        size = stream_to_file_with_limit(chunks, path, max_bytes)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return WorkdirEntry(rel.as_posix(), size)


def promote_network(
    db: Session, project: Project, rel_path: str, user: User, run: Run | None = None
) -> ImportedNetwork:
    """Promote a workdir .nc into a Network row owned by the project.

    Copies the source into a temp path and imports that copy, so the source
    file is never touched. Dedup inside import_network_file keys on the file
    hash and returns the existing row for a re-promotion of the same bytes.
    """
    source = resolve_workdir_file(project.id, rel_path)
    if source.suffix != ".nc":
        msg = f"Only .nc files can be promoted, got: {rel_path}"
        raise ValueError(msg)
    tmp = make_temp_path(user.id)
    shutil.copy(source, tmp)
    return import_network_file(
        tmp,
        original_filename=source.name,
        user_id=user.id,
        db=db,
        source_run_id=run.id if run else None,
        source_path=rel_path,
        project_id=project.id,
        owned=True,
        dest_dir=project_dir(project.id) / "networks",
    )
