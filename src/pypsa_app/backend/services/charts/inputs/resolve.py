"""File-bound charts through the files door: resolve each file to the hub, hash it
by content, and render through the content-hash cache.
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pypsa_app.backend.cache import get_cache_service
from pypsa_app.backend.services.projects.workdir import workdir_file
from pypsa_app.backend.workdir.manifest import read_manifest
from pypsa_app.backend.workdir.paths import project_dir
from runner.contentstore import is_digest

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

__all__ = ["InputFile", "content_hash", "resolve_inputs"]

_CHUNK = 1 << 20
_MEMO_TTL = 7 * 24 * 3600


@dataclass(frozen=True)
class InputFile:
    """A project file on the hub: its path, local location and content hash."""

    path: str
    local: Path
    sha256: str


def _sha256(local: Path) -> str:
    digest = hashlib.sha256()
    with local.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def content_hash(project: Project, path: str, local: Path) -> str:
    """The sha256 of the hub file `local`, from the manifest, store name or memo."""
    stat = local.stat()
    entry = next(
        (e for e in read_manifest(project_dir(project)).entries if e.path == path),
        None,
    )
    if entry is not None and entry.hash and entry.size == stat.st_size:
        return entry.hash
    if is_digest(local.name):
        return local.name
    key = f"filehash:{local}:{stat.st_size}:{stat.st_mtime_ns}"
    memo = get_cache_service()
    hit = memo.get(key)
    if isinstance(hit, str) and is_digest(hit):
        return hit
    digest = _sha256(local)
    memo.set(key, digest, ttl=_MEMO_TTL)
    return digest


async def resolve_inputs(
    db: Session, project: Project, paths: Sequence[str]
) -> list[InputFile]:
    """Each path brought to the hub through the door, with its content hash.

    Raises the door's `FileStateError` for a file the hub cannot serve.
    """
    out: list[InputFile] = []
    for path in paths:
        local = await workdir_file(db, project, path)
        digest = await asyncio.to_thread(content_hash, project, path, local)
        out.append(InputFile(path, local, digest))
    return out
