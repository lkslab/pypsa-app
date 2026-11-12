"""The door to a project's files that may live only on a compute backend.

`index` merges the hub tree with the manifest, `materialize` brings paths to the hub
(a store symlink, or a fetch from the backend that holds them), `refresh` re-indexes
one source.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import posixpath
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import sqlalchemy as sa

from pypsa_app.backend.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    PayloadTooLargeError,
)
from pypsa_app.backend.models import ComputeBackendRow
from pypsa_app.backend.services.runs.compute import resolve_backend
from pypsa_app.backend.services.runs.live import live_run
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.manifest import (
    ManifestEntry,
    apply_fetched,
    index_source,
    read_manifest,
    record_store_links,
)
from pypsa_app.backend.workdir.paths import content_store, project_dir
from pypsa_app.backend.workdir.tree import list_workdir, resolve_visible
from runner.contentstore import BUSY, Fill
from runner.mirrorfiles import FetchRequest

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from pypsa_app.backend.workdir.manifest import Manifest
    from runner.contentstore import Busy, Store

logger = logging.getLogger(__name__)

_MIB = 1024 * 1024
_CLAIM_POLL_S = 0.1


@dataclass(frozen=True)
class FileState:
    """Where one path stands after `materialize`.

    `present` and `fetched` are readable on the hub now. `remote` and `too_large` carry
    the size left to transfer, `live` the run that blocks the door.
    """

    path: str
    state: Literal["present", "fetched", "remote", "too_large", "missing", "live"]
    size: int | None = None
    source: str | None = None
    run_id: str | None = None
    mismatch: bool = False


def _state_body(s: FileState) -> dict[str, Any]:
    out: dict[str, Any] = {"state": s.state, "size": s.size, "source": s.source}
    if s.run_id is not None:
        out["run_id"] = s.run_id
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


FileStateError = RemoteFileError | LiveRunError | TooLargeFileError | MissingFileError

_STATE_ERRORS: dict[str, tuple[type[FileStateError], str]] = {
    "remote": (RemoteFileError, "File is on the compute backend and not fetched"),
    "too_large": (TooLargeFileError, "File is too large to fetch to the hub"),
    "missing": (MissingFileError, "File not found"),
    "live": (LiveRunError, "A run is live; its files are not settled"),
}


def raise_unless_servable(state: FileState) -> None:
    """Raise the error for a state the hub cannot serve."""
    if state.state in ("present", "fetched"):
        return
    cls, detail = _STATE_ERRORS[state.state]
    err = cls(f"{detail}: {state.path}")
    err.file_state = state
    raise err


@dataclass(frozen=True)
class DoorEntry:
    name: str
    path: str
    kind: Literal["dir", "file"]
    size: int | None
    state: Literal["present", "remote"]
    source: str | None


@dataclass(frozen=True)
class DoorListing:
    path: str
    entries: list[DoorEntry]
    stale: bool
    run_id: str | None


def _normalize(path: str) -> str:
    normalized = posixpath.normpath(path)
    return "" if normalized == "." else normalized


def _visible(path: str) -> bool:
    return not any(part.startswith(".") for part in path.split("/"))


def _is_file(entry: ManifestEntry) -> bool:
    """A file, or a file behind a cluster link (`find -L` gives it the target's size).
    A link to a directory has no size and is skipped."""
    return entry.kind == "file" or (entry.kind == "symlink" and entry.size is not None)


def _manifest_files(manifest: Manifest) -> dict[str, ManifestEntry]:
    return {e.path: e for e in manifest.entries if _is_file(e) and _visible(e.path)}


def _is_beneath(path: str, parent: str) -> bool:
    return parent == "" or path.startswith(parent + "/")


def index(db: Session, project: Project, dir: str) -> DoorListing:  # noqa: A002
    """The children of `dir`, the hub tree plus the manifest's files and dirs that are
    not on the hub, as `remote`. Touches no backend."""
    here = _normalize(dir)
    manifest = read_manifest(project_dir(project))
    remote: dict[str, DoorEntry] = {}
    known_dir = here == ""
    prefix = here + "/" if here else ""
    for entry in manifest.entries:
        if not _visible(entry.path) or (
            entry.kind == "symlink" and not _is_file(entry)
        ):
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


def is_manifest_file(project: Project, path: str) -> bool:
    """Whether the manifest lists `path` as a visible file, not a directory."""
    return _normalize(path) in _manifest_files(read_manifest(project_dir(project)))


def _on_hub(project: Project, path: str) -> Path | None:
    try:
        return resolve_visible(project, path, must_exist=True)
    except NotFoundError:
        return None


def _link(project: Project, path: str, store: Store, digest: str) -> None:
    """Point the workdir's `path` at the store object, replacing a stale link."""
    resolve_visible(project, path, must_exist=False)
    link = project_dir(project) / path
    link.parent.mkdir(parents=True, exist_ok=True)
    tmp = link.with_name(f".{link.name}.{uuid.uuid4().hex}.lnk")
    tmp.symlink_to(store.local_path(digest).resolve())
    try:
        tmp.replace(link)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


@dataclass
class _Pending:
    entry: ManifestEntry


@dataclass
class _Ready:
    """A file whose content is already in the store, still to be linked."""

    entry: ManifestEntry
    digest: str


def _classify(
    project: Project, path: str, manifest: Manifest, store: Store
) -> list[FileState | _Ready | _Pending]:
    """One requested path as ready states, store hits and fetches still to do."""
    files = _manifest_files(manifest)
    hub = _on_hub(project, path)
    beneath = [e for p, e in files.items() if _is_beneath(p, path)] if path else []
    if hub is not None and not (hub.is_dir() and beneath):
        return [
            FileState(
                path, "present", size=None if hub.is_dir() else hub.stat().st_size
            )
        ]
    if hub is None and path in files:
        beneath = [files[path]]
    if not beneath:
        return [FileState(path, "missing")]
    out: list[FileState | _Ready | _Pending] = []
    for entry in sorted(beneath, key=lambda e: e.path):
        if _on_hub(project, entry.path) is not None:
            out.append(FileState(entry.path, "present"))
        elif entry.hash and store.has(entry.hash):
            out.append(_Ready(entry, entry.hash))
        else:
            out.append(_Pending(entry))
    return out


def _plan(
    project: Project, wanted: list[str], store: Store
) -> tuple[Manifest, list[FileState | _Ready | _Pending]]:
    manifest = read_manifest(project_dir(project))
    planned: list[FileState | _Ready | _Pending] = []
    for path in wanted:
        try:
            planned.extend(_classify(project, path, manifest, store))
        except (NotFoundError, ForbiddenError):
            planned.append(FileState(path, "missing"))
    return manifest, planned


def _settle(
    project: Project,
    store: Store,
    manifest: Manifest,
    ready: list[_Ready],
    mismatches: set[str],
    gone: list[str],
) -> dict[str, FileState]:
    """Link every ready file, then write the store-link list and the manifest once."""
    workdir = project_dir(project)
    for item in ready:
        _link(project, item.entry.path, store, item.digest)
    record_store_links(workdir, [item.entry.path for item in ready])
    fetched = {
        item.entry.path: item.digest for item in ready if item.entry.hash != item.digest
    }
    if fetched or gone:
        apply_fetched(workdir, fetched, gone)
    states: dict[str, FileState] = {}
    for item in ready:
        header = manifest.sources.get(item.entry.source)
        states[item.entry.path] = FileState(
            item.entry.path,
            "fetched",
            size=store.size(item.digest),
            source=item.entry.source,
            run_id=header.run_id if header else None,
            mismatch=item.entry.path in mismatches,
        )
    return states


def _backend_for(db: Session, source: str) -> ComputeBackendRow | None:
    return db.scalars(
        sa.select(ComputeBackendRow).where(ComputeBackendRow.name == source)
    ).first()


def _usable_backend(db: Session, source: str) -> ComputeBackend | None:
    """The backend for `source`; None when it is unknown or inactive."""
    row = _backend_for(db, source)
    if row is None or not row.is_active:
        return None
    return resolve_backend(row)


async def _try_begin(store: Store, digest: str) -> Fill | Busy | None:
    """One non-waiting claim attempt; a claim won by a cancelled caller is closed."""
    task = asyncio.ensure_future(asyncio.to_thread(store.begin, digest, wait=False))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:

        def _release(done: asyncio.Future[Fill | Busy | None]) -> None:
            if not done.cancelled() and done.exception() is None:
                got = done.result()
                if isinstance(got, Fill):
                    got.close()

        task.add_done_callback(_release)
        raise


async def _claim(store: Store, digests: list[str]) -> tuple[dict[str, Fill], set[str]]:
    """Claim each digest in order, polling a busy one without a thread parked on it.

    Returns the fills held and the digests still busy after `files_claim_wait`
    seconds. The fills are closed if the wait is cancelled or fails.
    """
    fills: dict[str, Fill] = {}
    busy: set[str] = set()
    deadline = asyncio.get_running_loop().time() + settings.files_claim_wait
    try:
        for digest in digests:
            logged = False
            while True:
                got = await _try_begin(store, digest)
                if got is not BUSY:
                    break
                if asyncio.get_running_loop().time() >= deadline:
                    break
                if not logged:
                    logger.debug("Waiting on a busy fetch claim for %s", digest)
                    logged = True
                await asyncio.sleep(_CLAIM_POLL_S)
            if isinstance(got, Fill):
                fills[digest] = got
            elif got is BUSY:
                busy.add(digest)
    except BaseException:
        for fill in fills.values():
            fill.close()
        raise
    return fills, busy


async def _fetch_source(
    project: Project,
    entries: list[ManifestEntry],
    backend: ComputeBackend,
    store: Store,
    manifest: Manifest,
) -> dict[str, FileState]:
    """Fetch one source's entries in a single call, claiming each known hash first."""
    ready: list[_Ready] = []
    mismatches: set[str] = set()
    gone: list[str] = []
    results: dict[str, FileState] = {}
    outcomes = []
    to_fetch: list[ManifestEntry] = []
    with contextlib.ExitStack() as claims:
        fills, busy = await _claim(store, sorted({e.hash for e in entries if e.hash}))
        for fill in fills.values():
            claims.enter_context(fill)
        claimed = set(fills)
        for entry in entries:
            if entry.hash in busy:
                # Another request is still fetching it; do not hold this one up.
                results[entry.path] = FileState(
                    entry.path, "remote", size=entry.size, source=entry.source
                )
            elif entry.hash and entry.hash not in claimed:
                ready.append(_Ready(entry, entry.hash))
            else:
                to_fetch.append(entry)
        if to_fetch:
            requests = [
                FetchRequest(path=e.path, hash=e.hash, size=e.size or 0)
                for e in to_fetch
            ]
            outcomes = await backend.fetch(str(project_dir(project)), requests, store)
    by_path = {o.path: o for o in outcomes}
    for entry in to_fetch:
        outcome = by_path.get(entry.path)
        if outcome is None or outcome.digest is None:
            gone.append(entry.path)
            results[entry.path] = FileState(entry.path, "missing", source=entry.source)
            continue
        if outcome.expected is not None and outcome.expected != outcome.digest:
            mismatches.add(entry.path)
            logger.warning(
                "Fetched %s from %s hashes to %s, not the indexed %s",
                entry.path,
                entry.source,
                outcome.digest,
                outcome.expected,
            )
        ready.append(_Ready(entry, outcome.digest))
    results.update(
        await asyncio.to_thread(
            _settle, project, store, manifest, ready, mismatches, gone
        )
    )
    return results


def _blocked(total: int) -> Literal["too_large", "remote"] | None:
    if total > settings.files_fetch_cap_mib * _MIB:
        return "too_large"
    if total > settings.files_inline_fetch_mib * _MIB:
        return "remote"
    return None


async def materialize(
    db: Session, project: Project, paths: list[str]
) -> list[FileState]:
    """A state per requested path, bringing backend-only files to the hub.

    A directory path expands to a state per file beneath it. While a run is live every
    path is `live`. The sum of the bytes left to transfer decides between an inline
    fetch, `remote` (above `files_inline_fetch_mib`) and `too_large` (above
    `files_fetch_cap_mib`).
    """
    wanted = [_normalize(p) for p in paths]
    live = live_run(db, project)
    if live is not None:
        return [FileState(p, "live", run_id=str(live.id)) for p in wanted]

    store = content_store()
    manifest, planned = await asyncio.to_thread(_plan, project, wanted, store)

    pending = {p.entry.path: p.entry for p in planned if isinstance(p, _Pending)}
    blocked = _blocked(sum(e.size or 0 for e in pending.values()))

    results: dict[str, FileState] = {}
    ready = [p for p in planned if isinstance(p, _Ready)]
    if ready:
        results.update(
            await asyncio.to_thread(_settle, project, store, manifest, ready, set(), [])
        )
    by_source: dict[str, list[ManifestEntry]] = {}
    for entry in pending.values():
        if blocked is not None:
            results[entry.path] = FileState(
                entry.path, blocked, size=entry.size, source=entry.source
            )
        else:
            by_source.setdefault(entry.source, []).append(entry)
    for source, entries in by_source.items():
        backend = _usable_backend(db, source)
        if backend is None:
            results.update(
                {e.path: FileState(e.path, "missing", source=source) for e in entries}
            )
        else:
            results.update(
                await _fetch_source(project, entries, backend, store, manifest)
            )

    out: list[FileState] = []
    seen: set[str] = set()
    for item in planned:
        if isinstance(item, FileState):
            out.append(item)
            continue
        path = item.entry.path
        if path not in seen:
            seen.add(path)
            out.append(results[path])
    return out


async def materialize_file(db: Session, project: Project, path: str) -> FileState:
    """The state of one file; `missing` when the path is not a file."""
    wanted = _normalize(path)
    states = await materialize(db, project, [wanted])
    return next((s for s in states if s.path == wanted), FileState(wanted, "missing"))


async def refresh(db: Session, project: Project, source: str) -> None:
    """Re-index one source's mirror and replace its manifest entries."""
    backend = _usable_backend(db, source)
    if backend is None:
        msg = f"Backend not found: {source}"
        raise NotFoundError(msg)
    await index_source(
        backend,
        project_dir(project),
        source,
        None,
        settings.files_index_hash_budget,
    )
