"""The one fetch engine and its background driver, the fill.

`fetch_entries` brings one source's files to the hub with one fetch call each, putting
every file into the store and linking it as it arrives, so it turns present without
waiting for the rest. The caller runs it inline below the inline threshold; `run_fill`,
behind the `fill` job, runs it above.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import (
    OPEN_FILL_STATUSES,
    ComputeBackendRow,
    FileFill,
    Project,
)
from pypsa_app.backend.services.projects.file_state import FileState
from pypsa_app.backend.services.projects.publish import request_publish
from pypsa_app.backend.services.runs.compute import resolve_backend
from pypsa_app.backend.services.runs.live import current_run_id
from pypsa_app.backend.utils.errors import sanitize_error
from pypsa_app.backend.workdir.manifest import (
    apply_fetched,
    read_manifest,
)
from pypsa_app.backend.workdir.paths import content_store, project_dir
from pypsa_app.backend.workdir.tree import resolve_visible
from runner.contentstore import BUSY, Fill
from runner.mirrorfiles import FetchRequest

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import FillStatus
    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from pypsa_app.backend.workdir.manifest import ManifestEntry
    from runner.contentstore import Busy, Store
    from runner.mirrorfiles import FetchOutcome

logger = logging.getLogger(__name__)

_CLAIM_POLL_S = 0.1
_TICK_S = 1.0


def on_hub(project: Project, path: str) -> Path | None:
    try:
        return resolve_visible(project, path, must_exist=True, fetch=False)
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


def _backend_for(db: Session, source: str) -> ComputeBackendRow | None:
    return db.scalars(
        sa.select(ComputeBackendRow).where(ComputeBackendRow.name == source)
    ).first()


def usable_backend(db: Session, source: str) -> ComputeBackend | None:
    """The backend for `source`, None when it is unknown or inactive."""
    row = _backend_for(db, source)
    if row is None or not row.is_active:
        return None
    return resolve_backend(row)


async def _try_begin(store: Store, digest: str) -> Fill | Busy | None:
    """One non-waiting claim attempt, a claim won by a cancelled caller is closed."""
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


def open_fills(db: Session, project: Project) -> list[FileFill]:
    """The project's queued and running fills, oldest first."""
    return list(
        db.scalars(
            sa.select(FileFill)
            .where(
                FileFill.project_id == project.id,
                FileFill.status.in_(OPEN_FILL_STATUSES),
            )
            .order_by(FileFill.created_at, FileFill.id)
        )
    )


def start_fill(
    db: Session, project: Project, source: str, entries: list[ManifestEntry]
) -> FileFill:
    """Insert a queued fill for `entries` of one source, enqueue its job and commit."""
    ordered = sorted(entries, key=lambda e: e.path)
    fill = FileFill(
        project_id=project.id,
        source=source,
        paths=[e.path for e in ordered],
        status="queued",
        bytes_done=0,
        bytes_total=sum(e.size or 0 for e in ordered),
    )
    db.add(fill)
    db.flush()
    jobs.enqueue(db, "fill", fill.id, group_key=None)
    db.commit()
    return fill


async def _claim_one(
    store: Store,
    digest: str,
    claim_wait: float | None,
    should_stop: Callable[[], Awaitable[bool]] | None,
) -> Fill | Busy | None:
    """Claim one hash, polling while another holds it.

    None means the store holds it, `BUSY` that the wait ran out or `should_stop` said
    so. A `claim_wait` of None has no deadline.
    """
    loop = asyncio.get_running_loop()
    deadline = None if claim_wait is None else loop.time() + claim_wait
    logged = False
    while True:
        got = await _try_begin(store, digest)
        if got is not BUSY:
            return got
        if deadline is not None and loop.time() >= deadline:
            return got
        if should_stop is not None and await should_stop():
            return got
        if not logged:
            logger.debug("Waiting on a busy fetch claim for %s", digest)
            logged = True
        await asyncio.sleep(_CLAIM_POLL_S)


def settle_one(
    project: Project, store: Store, entry: ManifestEntry, digest: str, *, mismatch: bool
) -> FileState:
    """Link one arrived file, record it and write its hash into the manifest."""
    workdir = project_dir(project)
    _link(project, entry.path, store, digest)
    if entry.hash != digest:
        apply_fetched(workdir, {entry.path: digest}, [])
    header = read_manifest(workdir).sources.get(entry.source)
    return FileState(
        entry.path,
        "fetched",
        size=store.size(digest),
        source=entry.source,
        run_id=header.run_id if header else None,
        mismatch=mismatch,
    )


@dataclass(frozen=True)
class Settle:
    """Link a fetched or held digest and answer its state."""

    digest: str
    expected: str | None
    mismatch: bool


def decide_fetch(
    entry: ManifestEntry,
    outcome: FetchOutcome | None,
    before: str | None,
    running_id: Callable[[], str | None],
) -> FileState | Settle:
    """Decide what a fetch outcome means for `entry`, without side effects."""
    if outcome is None or outcome.digest is None:
        return FileState(entry.path, "missing", source=entry.source)
    mismatch = outcome.expected is not None and outcome.expected != outcome.digest
    live = running_id() or before
    if not outcome.stored or (mismatch and live is not None):
        return FileState(
            entry.path,
            "live" if live is not None else "remote",
            size=entry.size,
            source=entry.source,
            run_id=live,
        )
    return Settle(outcome.digest, outcome.expected, mismatch)


class _Progress:
    """The engine's byte count: finished files plus the one in flight."""

    def __init__(self, on_progress: Callable[[int], Awaitable[None]] | None) -> None:
        self._on_progress = on_progress
        self.done = 0
        self.reports: set[asyncio.Task[None]] = set()

    def note(self, inflight: int) -> None:
        """Report the bytes of the file in flight, from the backend's callback."""
        if self._on_progress is None:
            return
        task = asyncio.ensure_future(self._on_progress(self.done + inflight))
        self.reports.add(task)
        task.add_done_callback(self.reports.discard)

    async def drain(self) -> None:
        """Wait out the in-flight reports of the last fetch."""
        if self.reports:
            await asyncio.gather(*self.reports)

    async def finished(self, size: int) -> None:
        """Count one settled file and report the new total."""
        self.done += size
        if self._on_progress is not None:
            await self._on_progress(self.done)


class _Stop:
    """The step's answer when `should_stop` ended the engine."""


_STOP = _Stop()
_Step = FileState | Settle | _Stop


@dataclass(frozen=True)
class _Engine:
    """One `fetch_entries` call's inputs, with its per-entry step and finish."""

    project: Project
    workdir: str
    backend: ComputeBackend | None
    store: Store
    claim_wait: float | None
    running_id: Callable[[], str | None]
    should_stop: Callable[[], Awaitable[bool]] | None
    settle: Callable[..., FileState]
    progress: _Progress

    async def step(self, entry: ManifestEntry, claims: contextlib.ExitStack) -> _Step:
        """Claim `entry` into `claims` and fetch it, with no other side effect."""
        held = None
        if entry.hash:
            held = await _claim_one(
                self.store, entry.hash, self.claim_wait, self.should_stop
            )
            if held is BUSY:
                if self.should_stop is not None and await self.should_stop():
                    return _STOP
                return FileState(
                    entry.path, "remote", size=entry.size, source=entry.source
                )
            if isinstance(held, Fill):
                claims.enter_context(held)
        if held is None and entry.hash:
            return Settle(entry.hash, entry.hash, mismatch=False)
        if self.backend is None:
            # The claim found the bucket without the file.
            return FileState(entry.path, "missing", source=entry.source)
        before = self.running_id()
        outcomes = await self.backend.fetch(
            self.workdir,
            [FetchRequest(path=entry.path, hash=entry.hash, size=entry.size or 0)],
            self.store,
            on_progress=self.progress.note,
            discard_mismatch=before is not None,
        )
        await self.progress.drain()
        outcome = next((o for o in outcomes if o.path == entry.path), None)
        return decide_fetch(entry, outcome, before, self.running_id)

    async def finish(
        self, entry: ManifestEntry, decision: FileState | Settle
    ) -> FileState:
        """Apply `decision`'s side effects and answer the entry's state."""
        if isinstance(decision, FileState):
            if decision.state == "missing" and self.backend is not None:
                await asyncio.to_thread(
                    apply_fetched, project_dir(self.project), {}, [entry.path]
                )
            return decision
        if decision.mismatch:
            logger.warning(
                "Fetched %s from %s hashes to %s, not the indexed %s",
                entry.path,
                entry.source,
                decision.digest,
                decision.expected,
            )
        return await asyncio.to_thread(
            self.settle,
            self.project,
            self.store,
            entry,
            decision.digest,
            mismatch=decision.mismatch,
        )


async def fetch_entries(  # noqa: PLR0913
    project: Project,
    backend: ComputeBackend | None,
    entries: list[ManifestEntry],
    store: Store,
    *,
    claim_wait: float | None,
    running_id: Callable[[], str | None],
    on_progress: Callable[[int], Awaitable[None]] | None = None,
    should_stop: Callable[[], Awaitable[bool]] | None = None,
    settle: Callable[..., FileState] = settle_one,
) -> dict[str, FileState]:
    """Fetch `entries` in path order, one backend call each, and settle each on arrival.

    A file is claimed by its hash first. One the store holds is only linked, one another
    request holds past `claim_wait` answers `remote`, and `should_stop` ends the engine
    early. `decide_fetch` holds the rules for what a fetched outcome answers. Without a
    `backend` only the claim can bring a file in, from the bucket.
    `on_progress` gets the bytes of finished files plus the one in flight.
    """
    engine = _Engine(
        project,
        str(project_dir(project)),
        backend,
        store,
        claim_wait,
        running_id,
        should_stop,
        settle,
        _Progress(on_progress),
    )
    results: dict[str, FileState] = {}
    for entry in sorted(entries, key=lambda e: e.path):
        with contextlib.ExitStack() as claims:
            decision = await engine.step(entry, claims)
            if isinstance(decision, _Stop):
                break
            state = await engine.finish(entry, decision)
            if not isinstance(decision, Settle):
                results[entry.path] = state
                continue
        results[entry.path] = state
        await engine.progress.finished(state.size or 0)
    return results


class _Ticker:
    """The fill's progress and cancel flag against its row, at most once a tick."""

    def __init__(self, db: Session, fill: FileFill, tick_s: float) -> None:
        self.db = db
        self.tick_s = tick_s
        self.fill_id = fill.id
        self.latest = fill.bytes_done
        self.cancelled = False
        self._written = -1
        self._at = 0.0

    def flush(self) -> None:
        if self.latest != self._written:
            self.db.execute(
                sa.update(FileFill)
                .where(FileFill.id == self.fill_id)
                .values(bytes_done=self.latest)
            )
            self._written = self.latest
        job = jobs.open_job(self.db, "fill", self.fill_id)
        self.db.commit()
        if job is not None and job.cancel_requested:
            self.cancelled = True
        self._at = time.monotonic()

    async def progress(self, n: int) -> None:
        self.latest = n
        if time.monotonic() - self._at >= self.tick_s:
            self.flush()

    async def stopped(self) -> bool:
        return self.cancelled

    async def watch(self, engine: asyncio.Future[Any]) -> None:
        """Flush each tick and cancel the engine once the job's cancel flag is up."""
        while not engine.done():
            await asyncio.sleep(self.tick_s)
            self.flush()
            if self.cancelled:
                engine.cancel()


def _plan_entries(project: Project, fill: FileFill) -> list[ManifestEntry]:
    """The fill's entries still to fetch: indexed on its source and not on the hub."""
    indexed = {
        e.path: e
        for e in read_manifest(project_dir(project)).entries
        if e.source == fill.source
    }
    return [
        indexed[p] for p in fill.paths if p in indexed and on_hub(project, p) is None
    ]


async def run_fill(
    fill_id: uuid.UUID,
    *,
    tick_s: float = _TICK_S,
    settle: Callable[..., FileState] = settle_one,
) -> None:
    """Run one fill to `done`, `failed` or `cancelled` in its own session.

    It re-plans its paths, skipping what is already on the hub, so a re-run after a
    lapsed lease resumes. A row deleted with its project ends it quietly.
    """
    with new_session() as db:
        fill = db.get(FileFill, fill_id)
        project = None if fill is None else db.get(Project, fill.project_id)
        if fill is None or project is None:
            return
        fill.status = "running"
        db.commit()
        # Detached and loaded, a Session is not thread-safe across the settle thread.
        db.refresh(project)
        db.expunge(project)
        entries = _plan_entries(project, fill)
        remaining = sum(e.size or 0 for e in entries)
        ticker = _Ticker(db, fill, tick_s)
        ticker.latest = max(0, fill.bytes_total - remaining)
        backend = usable_backend(db, fill.source)
        if backend is None and not all(e.hash for e in entries):
            # Without a backend only the bucket delivers, and only by hash.
            _finish(db, fill, "failed", f"Backend not found: {fill.source}")
            return
        base = ticker.latest
        settled: list[FileState] = []

        def tracked(*args: Any, **kwargs: Any) -> FileState:
            settled.append(settle(*args, **kwargs))
            return settled[-1]

        async def progress(n: int) -> None:
            await ticker.progress(base + n)

        engine = asyncio.ensure_future(
            fetch_entries(
                project,
                backend,
                entries,
                content_store(),
                claim_wait=None,
                running_id=lambda: current_run_id(db, project),
                on_progress=progress,
                should_stop=ticker.stopped,
                settle=tracked,
            )
        )
        watcher = asyncio.ensure_future(ticker.watch(engine))
        try:
            await asyncio.wait({engine})
        finally:
            engine.cancel()
            watcher.cancel()
            await asyncio.gather(engine, watcher, return_exceptions=True)
        fill.bytes_done = ticker.latest
        if settled:
            request_publish(db, project.id, cause="write")
        if engine.cancelled() or ticker.cancelled:
            _finish(db, fill, "cancelled", None)
        elif (exc := engine.exception()) is not None:
            logger.warning("Fill failed", extra={"fill_id": str(fill_id)}, exc_info=exc)
            _finish(db, fill, "failed", sanitize_error(exc))
        elif backend is None and (lost := _missing_paths(engine.result())):
            _finish(db, fill, "failed", f"Not in the shared store: {', '.join(lost)}")
        else:
            _finish(db, fill, "done", None)


def _missing_paths(results: dict[str, FileState]) -> list[str]:
    return sorted(p for p, s in results.items() if s.state == "missing")


def _finish(db: Session, fill: FileFill, status: FillStatus, error: str | None) -> None:
    fill.status = status
    fill.error = error
    db.commit()
