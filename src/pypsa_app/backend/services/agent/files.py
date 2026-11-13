"""The agent's file door: implicit small reads and explicit fetches."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import ConflictError
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.projects import files
from pypsa_app.backend.services.projects.workdir import read_workdir_file

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.services.projects.file_state import FileState

READ_FETCH_CAP = 1024 * 1024

# Worst first, the state a path reports when its files differ.
_WORST_FIRST = (
    "live",
    "too_large",
    "filling",
    "remote",
    "missing",
    "fetched",
    "present",
)


@dataclass(frozen=True)
class FetchedPath:
    """One requested path: its worst file state and what is left to transfer."""

    path: str
    state: str
    files: int
    size: int | None
    bytes_done: int | None
    bytes_total: int | None
    detail: str | None


def _refusal(state: FileState) -> str:
    path = state.path
    if state.state == "live":
        return f"{files.STATE_ERRORS['live'][1]}: {path}"
    if state.state == "filling":
        return (
            f"{path} is being fetched in the background"
            f"{_progress(state.bytes_done, state.bytes_total)}; "
            "call fetch_files again to check on it"
        )
    size = "an unknown size" if state.size is None else f"{state.size} bytes"
    return (
        f"{path} is {size} on {state.source}, not on the hub and above the "
        f"{READ_FETCH_CAP} byte read limit; call fetch_files(['{path}']) to fetch it"
    )


def _progress(done: int | None, total: int | None) -> str:
    if done is None or total is None:
        return ""
    return f" ({done}/{total} bytes)"


async def read_project_file(
    db: Session, access: Access, path: str, limit: int
) -> bytes:
    """Up to `limit` bytes of a project file, fetching a small cluster-only one first.

    Raises `ConflictError` for a file that stays off the hub, above the read cap,
    filling, or blocked by a live run.
    """
    require(access, ProjectRole.EDITOR)
    state = await files.materialize_file(
        db, access.project, path, cap_bytes=READ_FETCH_CAP
    )
    if state.state in ("remote", "too_large", "filling", "live"):
        raise ConflictError(_refusal(state))
    return await asyncio.to_thread(read_workdir_file, access.project, path, limit)


def _aggregate(path: str, group: list[FileState]) -> FetchedPath:
    worst = next(s for s in _WORST_FIRST if any(f.state == s for f in group))
    blocking = [f for f in group if f.state == worst]
    sizes = [f.size for f in group if f.size is not None]
    # Every file in a fill carries the fill's own progress, so count each fill once.
    filling = list({f.fill_id: f for f in group if f.bytes_done is not None}.values())
    detail = None
    if worst == "live":
        detail = files.STATE_ERRORS["live"][1]
    elif worst in ("remote", "too_large"):
        detail = f"on {blocking[0].source}"
    elif worst == "missing":
        detail = "not found"
    return FetchedPath(
        path,
        worst,
        len(group),
        sum(sizes) if sizes else None,
        sum(f.bytes_done or 0 for f in filling) if filling else None,
        sum(f.bytes_total or 0 for f in filling) if filling else None,
        detail,
    )


async def fetch_project_files(
    db: Session,
    access: Access,
    paths: list[str],
    refresh: bool,  # noqa: FBT001 a plain flag of the tool
) -> list[FetchedPath]:
    """Bring each path, a file or a directory, to the hub, one result per path.

    `refresh` re-indexes every manifest source first. Raises the service's error when
    a run is live during the refresh.
    """
    require(access, ProjectRole.EDITOR)
    project = access.project
    if refresh:
        await files.refresh_sources(db, project, None)
    wanted = [files.normalize(p) for p in paths]
    states = await files.materialize(db, project, wanted)
    return [
        _aggregate(
            path, [s for s in states if s.path == w or files.is_beneath(s.path, w)]
        )
        for path, w in zip(paths, wanted, strict=True)
    ]
