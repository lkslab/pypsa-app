"""The door to a project's files that may live only on a compute backend.

`index` merges the hub tree with the manifest, `materialize` brings paths to the hub
(a store symlink, or a fetch from the backend that holds them), `refresh` re-indexes
one source.
"""

from __future__ import annotations

import asyncio
import logging
import posixpath
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

from pypsa_app.backend.errors import (
    ConflictError,
    ErrorCode,
    ForbiddenError,
    NotFoundError,
    PayloadTooLargeError,
)
from pypsa_app.backend.services.projects.file_state import FileState
from pypsa_app.backend.services.projects.fill import (
    fetch_entries,
    on_hub,
    open_fills,
    settle_one,
    start_fill,
    usable_backend,
)
from pypsa_app.backend.services.projects.project import detached_project
from pypsa_app.backend.services.projects.publish import request_publish
from pypsa_app.backend.services.runs.live import (
    RunInProgressError,
    current_run_id,
    live_run,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.manifest import (
    ManifestEntry,
    index_source,
    read_manifest,
)
from pypsa_app.backend.workdir.paths import content_store, project_dir
from pypsa_app.backend.workdir.tree import (
    is_lazy_link,
    list_workdir,
    visible_stat,
    walk_visible,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import FileFill, Project
    from pypsa_app.backend.workdir.manifest import Manifest, SourceHeader
    from runner.contentstore import Store

logger = logging.getLogger(__name__)

_MIB = 1024 * 1024


def _state_body(s: FileState) -> dict[str, Any]:
    out: dict[str, Any] = {
        "path": s.path,
        "state": s.state,
        "size": s.size,
        "source": s.source,
    }
    if s.run_id is not None:
        out["run_id"] = s.run_id
    if s.bytes_done is not None:
        out["bytes_done"] = s.bytes_done
    if s.bytes_total is not None:
        out["bytes_total"] = s.bytes_total
    if s.fill_id is not None:
        out["fill_id"] = s.fill_id
    return out


class RemoteFileError(ConflictError):
    """The file lives only on its backend and is above the inline fetch threshold."""

    file_state: FileState

    def extras(self) -> dict[str, Any]:
        return _state_body(self.file_state)


class LiveRunError(ConflictError):
    """A run is live, so the files are not settled."""

    file_state: FileState

    def extras(self) -> dict[str, Any]:
        return _state_body(self.file_state)


class FillingFileError(ConflictError):
    """A background fill is bringing the file to the hub."""

    code = ErrorCode.FILE_FILLING
    file_state: FileState

    def extras(self) -> dict[str, Any]:
        return _state_body(self.file_state)


class TooLargeFileError(PayloadTooLargeError):
    """The file is above the hub's fetch cap."""

    file_state: FileState

    def extras(self) -> dict[str, Any]:
        return _state_body(self.file_state)


class MissingFileError(NotFoundError):
    """The file is gone from the hub and its backend."""

    file_state: FileState

    def extras(self) -> dict[str, Any]:
        return _state_body(self.file_state)


FileStateError = (
    RemoteFileError
    | LiveRunError
    | FillingFileError
    | TooLargeFileError
    | MissingFileError
)

STATE_ERRORS: dict[str, tuple[type[FileStateError], str]] = {
    "remote": (RemoteFileError, "File is on the compute backend and not fetched"),
    "too_large": (TooLargeFileError, "File is too large to fetch to the hub"),
    "missing": (MissingFileError, "File not found"),
    "filling": (FillingFileError, "A background fetch is bringing the file to the hub"),
    "live": (LiveRunError, "A run is live; its files are not settled"),
}


def raise_unless_servable(state: FileState) -> None:
    """Raise the error for a state the hub cannot serve."""
    if state.state in ("present", "fetched"):
        return
    cls, detail = STATE_ERRORS[state.state]
    err = cls(f"{detail}: {state.path}")
    err.file_state = state
    raise err


@dataclass(frozen=True)
class DoorEntry:
    name: str
    path: str
    kind: Literal["dir", "file"]
    size: int | None
    state: Literal["present", "remote", "filling"]
    source: str | None
    bytes_done: int | None = None
    bytes_total: int | None = None


@dataclass(frozen=True)
class DoorListing:
    path: str
    entries: list[DoorEntry]
    stale: bool
    run_id: str | None


def normalize(path: str) -> str:
    normalized = posixpath.normpath(path)
    return "" if normalized == "." else normalized


def _visible(path: str) -> bool:
    return not any(part.startswith(".") for part in path.split("/"))


def _is_file(entry: ManifestEntry) -> bool:
    """A file, or a file behind a cluster link (`find -L` gives it the target's size).
    A link to a directory has no size and is skipped."""
    return entry.kind == "file" or (entry.kind == "symlink" and entry.size is not None)


def _listed(entry: ManifestEntry) -> bool:
    """A visible entry that is not a link to a directory."""
    return _visible(entry.path) and not (entry.kind == "symlink" and entry.size is None)


def _manifest_files(manifest: Manifest) -> dict[str, ManifestEntry]:
    return {e.path: e for e in manifest.entries if _listed(e) and _is_file(e)}


def is_beneath(path: str, parent: str) -> bool:
    return parent == "" or path.startswith(parent + "/")


@dataclass(frozen=True)
class FillProgress:
    """The progress of an open fill, detached from its row."""

    fill_id: str
    bytes_done: int
    bytes_total: int

    @classmethod
    def of(cls, fill: FileFill) -> FillProgress:
        return cls(str(fill.id), fill.bytes_done, fill.bytes_total)


def _filling_by_path(fills: list[FileFill]) -> dict[str, FillProgress]:
    """Each path of an open fill to the oldest fill that holds it."""
    out: dict[str, FillProgress] = {}
    for fill in fills:
        progress = FillProgress.of(fill)
        for path in fill.paths:
            out.setdefault(path, progress)
    return out


def index(db: Session, project: Project, dir: str) -> DoorListing:  # noqa: A002
    """The children of `dir`, the hub tree plus the manifest's files and dirs that are
    not on the hub, as `remote`. Touches no backend."""
    here = normalize(dir)
    manifest = read_manifest(project_dir(project))
    remote: dict[str, DoorEntry] = {}
    filling = _filling_by_path(open_fills(db, project))
    known_dir = here == ""
    prefix = here + "/" if here else ""
    for entry in manifest.entries:
        if not _listed(entry):
            continue
        if entry.path == here and entry.kind == "dir":
            known_dir = True
        if not entry.path.startswith(prefix) or entry.path == here:
            continue
        known_dir = True
        head, _, rest = entry.path[len(prefix) :].partition("/")
        path = prefix + head
        if rest or entry.kind == "dir":
            remote.setdefault(
                head, DoorEntry(head, path, "dir", None, "remote", entry.source)
            )
        elif (fill := filling.get(path)) is not None:
            remote[head] = DoorEntry(
                head,
                path,
                "file",
                entry.size,
                "filling",
                entry.source,
                fill.bytes_done,
                fill.bytes_total,
            )
        else:
            remote[head] = DoorEntry(
                head, path, "file", entry.size, "remote", entry.source
            )

    try:
        hub = list_workdir(project, here)
    except NotFoundError:
        if not known_dir:
            raise
        hub = []
    merged = {
        e.name: DoorEntry(e.name, e.path, e.kind, e.size, "present", None) for e in hub
    }
    for name, door_entry in remote.items():
        merged.setdefault(name, door_entry)
    ordered = sorted(merged.values(), key=lambda e: (e.kind != "dir", e.name.lower()))
    live = live_run(db, project)
    return DoorListing(
        path=here,
        entries=ordered,
        stale=live is not None,
        run_id=str(live.id) if live else None,
    )


@dataclass
class Pending:
    """A file still to arrive."""

    entry: ManifestEntry


@dataclass
class Ready:
    """A file whose content is already in the store, still to be linked."""

    entry: ManifestEntry
    digest: str


def _hub_states(project: Project, path: str, hub: Path) -> list[FileState]:
    """The `present` states of a hub path: the file, or each file under a directory."""
    if not hub.is_dir():
        return [FileState(path, "present", size=visible_stat(project, path, hub)[0])]
    listed = walk_visible(project, path, fetch=False)
    if not listed:
        return [FileState(path, "present")]
    return [
        FileState(
            posixpath.join(path, rel),
            "present",
            size=visible_stat(project, posixpath.join(path, rel), target)[0],
        )
        for rel, target in listed
    ]


def _file_size(project: Project, path: str, hub: Path) -> int | None:
    """The size of a hub file, lazy blob included, None for anything else."""
    if hub.is_file() or is_lazy_link(hub):
        return visible_stat(project, path, hub)[0]
    return None


def _classify(
    project: Project,
    path: str,
    files: dict[str, ManifestEntry],
    store: Store,
    *,
    file_only: bool = False,
) -> list[FileState | Ready | Pending]:
    """One requested path as ready states, store hits and fetches still to do.

    `files` is the manifest's listed files by path. With `file_only` a directory is
    `missing`: only the exact file is classified.
    """
    hub = on_hub(project, path)
    if file_only:
        if hub is not None:
            if hub.is_file() or is_lazy_link(hub):
                size = visible_stat(project, path, hub)[0]
                return [FileState(path, "present", size=size)]
            return [FileState(path, "missing")]
        if path not in files:
            return [FileState(path, "missing")]
        beneath = [files[path]]
    else:
        beneath = [e for p, e in files.items() if is_beneath(p, path)] if path else []
        if hub is not None and not (hub.is_dir() and beneath):
            return [*_hub_states(project, path, hub)]
        if hub is None and path in files:
            beneath = [files[path]]
    if not beneath:
        return [FileState(path, "missing")]
    out: list[FileState | Ready | Pending] = []
    for entry in sorted(beneath, key=lambda e: e.path):
        placed = on_hub(project, entry.path)
        if placed is not None:
            out.append(
                FileState(
                    entry.path,
                    "present",
                    size=_file_size(project, entry.path, placed),
                )
            )
        elif entry.hash and store.holds(entry.hash):
            out.append(Ready(entry, entry.hash))
        else:
            out.append(Pending(entry))
    return out


def _plan(
    project: Project, wanted: list[str], store: Store, *, file_only: bool = False
) -> list[FileState | Ready | Pending]:
    files = _manifest_files(read_manifest(project_dir(project)))
    planned: list[FileState | Ready | Pending] = []
    for path in wanted:
        try:
            planned.extend(_classify(project, path, files, store, file_only=file_only))
        except (NotFoundError, ForbiddenError):
            planned.append(FileState(path, "missing"))
    return planned


def _blocked(
    total: int, cap_bytes: int | None, fetch_cap_bytes: int
) -> Literal["too_large", "remote"] | None:
    if total > fetch_cap_bytes:
        return "too_large"
    if cap_bytes is not None and total > cap_bytes:
        return "remote"
    return None


def _all_live(
    planned: list[FileState | Ready | Pending], run_id: str
) -> list[FileState]:
    """The plan with every path not on the hub turned into `live`."""
    out: list[FileState] = []
    seen: set[str] = set()
    for item in planned:
        if isinstance(item, FileState) and item.state == "present":
            out.append(item)
            continue
        path = item.path if isinstance(item, FileState) else item.entry.path
        if path not in seen:
            seen.add(path)
            out.append(FileState(path, "live", run_id=run_id))
    return out


def _joined(fill: FillProgress, entry: ManifestEntry) -> FileState:
    return FileState(
        entry.path,
        "filling",
        size=entry.size,
        source=entry.source,
        bytes_done=fill.bytes_done,
        bytes_total=fill.bytes_total,
        fill_id=fill.fill_id,
    )


@dataclass(frozen=True)
class Resolution:
    """What a plan settles to, and the work left to bring the rest to the hub."""

    # Set only under a live run, and then the whole reply.
    answer: list[FileState] | None = None
    # The filling, too_large and remote states, which need no work.
    settled: dict[str, FileState] = field(default_factory=dict)
    ready: list[Ready] = field(default_factory=list)
    # Entries to fetch, by source in first-seen order.
    fetch: dict[str, list[ManifestEntry]] = field(default_factory=dict)
    background: bool = False


def resolve(
    planned: list[FileState | Ready | Pending],
    filling: Mapping[str, FillProgress],
    *,
    live: str | None,
    cap_bytes: int | None,
    fetch_cap_bytes: int,
    inline_bytes: int,
) -> Resolution:
    """Settle a plan by precedence: present, live, filling, store hit, then fetch.

    `live` is the id of a live run, if any. The bytes still to fetch decide the rest:
    above `fetch_cap_bytes` `too_large`, above `cap_bytes` `remote`, else a fetch, in
    the background above `inline_bytes`.
    """
    if live is not None:
        return Resolution(answer=_all_live(planned, live))
    settled: dict[str, FileState] = {}
    ready: list[Ready] = []
    pending: dict[str, ManifestEntry] = {}
    for item in planned:
        if isinstance(item, FileState):
            continue
        progress = filling.get(item.entry.path)
        if progress is not None:
            settled[item.entry.path] = _joined(progress, item.entry)
        elif isinstance(item, Ready):
            ready.append(item)
        else:
            pending[item.entry.path] = item.entry

    total = sum(e.size or 0 for e in pending.values())
    blocked = _blocked(total, cap_bytes, fetch_cap_bytes)
    if blocked is not None:
        for entry in pending.values():
            settled[entry.path] = FileState(
                entry.path, blocked, size=entry.size, source=entry.source
            )
        return Resolution(settled=settled, ready=ready)
    fetch: dict[str, list[ManifestEntry]] = {}
    for entry in pending.values():
        fetch.setdefault(entry.source, []).append(entry)
    return Resolution(
        settled=settled, ready=ready, fetch=fetch, background=total > inline_bytes
    )


def _in_request_order(
    planned: list[FileState | Ready | Pending], results: dict[str, FileState]
) -> list[FileState]:
    """The answer in plan order, a planned state kept in place, the rest once each."""
    out: list[FileState] = []
    seen: set[str] = set()
    for item in planned:
        if isinstance(item, FileState):
            out.append(item)
        elif item.entry.path not in seen:
            seen.add(item.entry.path)
            out.append(results[item.entry.path])
    return out


def _link_ready(
    project: Project, store: Store, ready: list[Ready]
) -> dict[str, FileState]:
    """Link each store hit and write the manifest, touching no session."""
    return {
        item.entry.path: settle_one(
            project, store, item.entry, item.digest, mismatch=False
        )
        for item in ready
    }


async def _pull_without_backend(
    db: Session,
    detached: Project,
    project: Project,
    store: Store,
    source: str,
    entries: list[ManifestEntry],
    *,
    background: bool,
) -> dict[str, FileState]:
    """States for a source with no usable backend, where only the bucket delivers.

    Every hashed entry goes to the claim, which finds the bucket holding it or not.
    Without a shared tier nothing can deliver, so every entry answers `missing`.
    """
    out = {e.path: FileState(e.path, "missing", source=e.source) for e in entries}
    hashed = [e for e in entries if e.hash]
    if not hashed or not store.shared:
        return out
    if background:
        fill = FillProgress.of(start_fill(db, project, source, hashed))
        out.update({e.path: _joined(fill, e) for e in hashed})
    else:
        out.update(
            await fetch_entries(
                detached,
                None,
                hashed,
                store,
                claim_wait=settings.files_claim_wait,
                running_id=lambda: current_run_id(db, project),
            )
        )
    return out


def peek(db: Session, project: Project, paths: list[str]) -> list[FileState]:
    """A state per path without fetching, filling or touching a backend.

    Each path is a single file, as under `file_only`. Precedence as in `materialize`:
    a hub file is `present` (with size and `mtime_ns`); under a live run every other
    path is `live`; a path in an open fill is `filling`; a manifest entry, store hit
    included, is `remote`; anything else is `missing`.
    """
    store = content_store()
    planned = _plan(project, [normalize(p) for p in paths], store, file_only=True)
    live = current_run_id(db, project)
    if live is not None:
        return [_stamped(project, s) for s in _all_live(planned, live)]
    filling = _filling_by_path(open_fills(db, project))
    out: list[FileState] = []
    for item in planned:
        if isinstance(item, FileState):
            out.append(_stamped(project, item))
            continue
        entry = item.entry
        progress = filling.get(entry.path)
        if progress is not None:
            out.append(_joined(progress, entry))
        else:
            out.append(
                FileState(entry.path, "remote", size=entry.size, source=entry.source)
            )
    return out


def _stamped(project: Project, state: FileState) -> FileState:
    """A `present` state with the hub file's mtime."""
    if state.state != "present":
        return state
    hub = on_hub(project, state.path)
    try:
        mtime_ns = (
            visible_stat(project, state.path, hub)[1] if hub is not None else None
        )
    except FileNotFoundError:
        return FileState(state.path, "missing")
    return replace(state, mtime_ns=mtime_ns)


async def materialize(
    db: Session,
    project: Project,
    paths: list[str],
    *,
    cap_bytes: int | None = None,
    file_only: bool = False,
) -> list[FileState]:
    """A state per requested path, bringing backend-only files to the hub.

    A directory path expands to a state per file beneath it. Resolution order: a
    hub-present path is `present`; while a run is live every other path is `live`; a
    path inside an open fill is `filling` with its progress; a store hit is linked.
    The sum of the bytes left to transfer then decides: above `files_fetch_cap_mib`
    `too_large`, above `cap_bytes` `remote`, up to `files_inline_fetch_mib` an inline
    fetch, above it one background fill per source, answered `filling`.
    """
    wanted = [normalize(p) for p in paths]
    store = content_store()
    # Detached: the settle threads read it, and a Session is not thread-safe.
    detached = detached_project(project)
    planned = await asyncio.to_thread(
        _plan, project, wanted, store, file_only=file_only
    )

    live = current_run_id(db, project)
    filling = {} if live is not None else _filling_by_path(open_fills(db, project))
    plan = resolve(
        planned,
        filling,
        live=live,
        cap_bytes=cap_bytes,
        fetch_cap_bytes=settings.files_fetch_cap_mib * _MIB,
        inline_bytes=settings.files_inline_fetch_mib * _MIB,
    )
    if plan.answer is not None:
        return plan.answer

    results = dict(plan.settled)
    if plan.ready:
        results.update(
            await asyncio.to_thread(_link_ready, detached, store, plan.ready)
        )
    for source, entries in plan.fetch.items():
        backend = usable_backend(db, source)
        if backend is None:
            results.update(
                await _pull_without_backend(
                    db,
                    detached,
                    project,
                    store,
                    source,
                    entries,
                    background=plan.background,
                )
            )
        elif plan.background:
            fill = FillProgress.of(start_fill(db, project, source, entries))
            results.update({e.path: _joined(fill, e) for e in entries})
        else:
            results.update(
                await fetch_entries(
                    detached,
                    backend,
                    entries,
                    store,
                    claim_wait=settings.files_claim_wait,
                    running_id=lambda: current_run_id(db, project),
                )
            )
    if any(s.state == "fetched" for s in results.values()):
        request_publish(db, project.id, cause="write")
        db.commit()
    return _in_request_order(planned, results)


async def materialize_file(
    db: Session, project: Project, path: str, *, cap_bytes: int | None = None
) -> FileState:
    """The state of one file, `missing` for a directory or no file."""
    wanted = normalize(path)
    states = await materialize(
        db, project, [wanted], cap_bytes=cap_bytes, file_only=True
    )
    return next((s for s in states if s.path == wanted), FileState(wanted, "missing"))


async def refresh(db: Session, project: Project, source: str) -> SourceHeader:
    """Re-index one source's mirror and replace its manifest entries.

    The header keeps the last collect's run id and gets `refreshed_at`. Raises
    `RunInProgressError` while a run is live and `NotFoundError` for an unknown or
    inactive source.
    """
    live = live_run(db, project)
    if live is not None:
        raise RunInProgressError(live)
    backend = usable_backend(db, source)
    if backend is None:
        msg = f"Backend not found: {source}"
        raise NotFoundError(msg)
    workdir = project_dir(project)
    await index_source(
        backend,
        workdir,
        source,
        None,
        settings.files_index_hash_budget,
        refresh=True,
    )
    return read_manifest(workdir).sources[source]


async def refresh_sources(
    db: Session, project: Project, sources: list[str] | None
) -> dict[str, SourceHeader]:
    """Refresh each named source, or every usable manifest source for None.

    Explicit names are all validated before any is indexed, so an unknown or
    inactive one raises `NotFoundError` with nothing refreshed. With None, manifest
    sources whose backend is deleted or inactive are skipped.
    """
    if sources is None:
        listed = list(read_manifest(project_dir(project)).sources)
        names = [n for n in listed if usable_backend(db, n) is not None]
    else:
        names = list(dict.fromkeys(sources))
        for name in names:
            if usable_backend(db, name) is None:
                msg = f"Backend not found: {name}"
                raise NotFoundError(msg)
    return {name: await refresh(db, project, name) for name in names}
