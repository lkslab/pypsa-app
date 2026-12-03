"""A scripted `ComputeBackend` double for the run body's lifecycle tests.

`FakeComputeBackend` walks a fixed sequence of backend responses, shared
because one run body (`worker/jobs/run.py`) drives local and HPC runs alike.
"""

from __future__ import annotations

import asyncio
import hashlib
import posixpath
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from pypsa_app.backend.services.runs import compute
from pypsa_app.backend.services.runs.compute import (
    CollectResult,
    ProposalState,
    contained_path,
)
from runner.mirrorfiles import FetchOutcome, FetchRequest, MirrorEntry
from runner.models import HealthResponse, JobStatusResponse, TailResponse

if TYPE_CHECKING:
    from collections.abc import Callable

    from runner.contentstore import Store
    from runner.control import Stream
    from runner.models import JobCreate, UsageSample

__all__ = [
    "BlockingCollectBackend",
    "FakeComputeBackend",
    "install_fake_backend",
]

# The default `health()` answer, matching the fixed value every caller got
# before `health_response` became settable.
_DEFAULT_HEALTH = HealthResponse(status="ok", transport=True, runtime="unsafe-process")


class FakeComputeBackend:
    """Walks a scripted sequence of backend job-status responses.

    ``create`` and ``status`` share one position in ``statuses``: the first
    call (``create``, or a bare ``status`` in a test that skips it) reads
    entry 0, and *every* call after that — another ``create`` retry included,
    since the launch task can retry a transient failure — advances one step
    further, holding on the last entry once exhausted. An entry that is an
    ``Exception`` instance is raised instead of returned. A returned entry's
    ``job_id`` is substituted for the one it was actually called with, the
    same way a real backend echoes it back.

    ``tail`` hands out ``console``/``events`` text one entry per call (each
    stream keeping its own position, holding on the last entry once
    exhausted; empty string once a stream's list is exhausted with none
    given), and reports ``exited`` off the current status rather than
    advancing anything itself. An entry that is an ``Exception`` instance is
    raised instead of returned, same as a ``statuses`` entry, so a test can
    script a transient tail failure on a specific call.

    ``health()`` returns ``health_response`` verbatim (default: a healthy
    ``unsafe-process`` report), mutable on the instance after construction —
    a startup-probe or `/health` test that only cares about health can build
    one with no ``statuses`` at all.

    ``usage()`` walks ``usage_samples``, one list per call, holding on the last
    entry once exhausted and answering ``[]`` when none is given. An ``Exception``
    entry is raised. ``usage_calls`` records ``(job_id, workdir, final)`` and
    ``events`` the order of ``usage`` and ``delete`` calls.

    ``collect()`` returns ``collect_result`` verbatim (default: an empty
    ``CollectResult``), mutable on the instance after construction the same
    way ``health_response`` is. An ``Exception`` instance is raised instead
    of returned, same as a ``statuses`` entry. ``on_collect``, when set, is
    called inside ``collect`` after the call is recorded and before it returns
    or raises, so a test can sleep or inspect the database mid-pull.
    """

    def __init__(
        self,
        statuses: list[JobStatusResponse | Exception] = (),  # type: ignore[assignment]
        console: list[str | Exception] = (),  # type: ignore[assignment]
        events: list[str | Exception] = (),  # type: ignore[assignment]
        health_response: HealthResponse | None = _DEFAULT_HEALTH,
        collect_result: CollectResult | Exception = CollectResult(),
        *,
        shares_storage: bool = True,
        usage_samples: list[list[UsageSample] | Exception] = (),  # type: ignore[assignment]
        remote_files: dict[str, bytes] = {},
    ) -> None:
        self._shares_storage = shares_storage
        # Workdir-relative path -> bytes, what `index` lists and `fetch` serves.
        self.remote_files: dict[str, bytes] = dict(remote_files)
        # Paths `index` reports without a hash.
        self.hashless: set[str] = set()
        # Paths `index` reports as `find -L` does a file behind a link: kind "symlink"
        # with the target's size and hash.
        self.linked: set[str] = set()
        # Paths `fetch` skips: no `FetchOutcome` at all, no progress.
        self.omitted: set[str] = set()
        # Paths `fetch` answers `stored=False` without writing to the store.
        self.unstored: set[str] = set()
        # The paths of each `fetch` call, in order.
        self.fetched: list[list[str]] = []
        # When set, `fetch` parks until the event is set.
        self.fetch_gate: asyncio.Event | None = None
        self.usage_samples = list(usage_samples)
        self.usage_calls: list[tuple[str, str, bool]] = []
        self.events: list[str] = []
        self._statuses = statuses
        self._console = list(console)
        self._events = list(events)
        self.health_response = health_response
        self.collect_result = collect_result
        self.on_collect: Callable[[], None] | None = None
        self._position = 0
        self._console_calls = 0
        self._events_calls = 0
        self._current: JobStatusResponse | None = None
        self.created: list[tuple[str, JobCreate]] = []
        # One `time.monotonic()` reading per `create` call, in order, so a
        # test can prove one run's launch happened only after another's.
        self.created_at: list[float] = []
        self.cancelled: list[str] = []
        self.deleted: list[str] = []
        self.created_keep: list[list[str]] = []
        # Every (job_id, workdir, pull) a collect call was made with, in order.
        self.collected: list[tuple[str, str, list[str] | None]] = []
        # What `deliver_proposal` answers or raises, and the calls it recorded.
        self.proposal_state: ProposalState | Exception = "none"
        self.proposals: list[tuple[str, str]] = []
        self.index_calls = 0
        # Every (stream, offset) a tail call was made with, in order, so a
        # test can assert an offset actually carried forward across ticks.
        self.tail_calls: list[tuple[Stream, int]] = []
        self.health_calls = 0
        # Workdir-relative path -> file text, what `read_workdir_tail` serves.
        self.workdir_files: dict[str, str] = {}

    def _next(self, job_id: str) -> JobStatusResponse:
        index = min(self._position, len(self._statuses) - 1)
        self._position += 1
        entry = self._statuses[index]
        if isinstance(entry, Exception):
            raise entry
        current = entry.model_copy(update={"job_id": job_id})
        self._current = current
        return current

    @property
    def image_digest(self) -> None:
        return None

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def ensure_env(self, workdir: str) -> None:
        pass

    async def create(
        self, job_id: str, spec: JobCreate
    ) -> tuple[JobStatusResponse, bool]:
        self.created.append((job_id, spec))
        self.created_keep.append(spec.keep)
        self.created_at.append(time.monotonic())
        return self._next(job_id), True

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        return self._next(job_id)

    async def tail(
        self,
        job_id: str,
        workdir: str,
        stream: Stream,
        offset: int,
        limit: int = 65536,
    ) -> TailResponse:
        self.tail_calls.append((stream, offset))
        if stream == "console":
            index = min(self._console_calls, max(len(self._console) - 1, 0))
            entry = self._console[index] if self._console else ""
            self._console_calls += 1
        else:
            index = min(self._events_calls, max(len(self._events) - 1, 0))
            entry = self._events[index] if self._events else ""
            self._events_calls += 1
        if isinstance(entry, Exception):
            raise entry
        data = entry
        exited = self._current is not None and self._current.state == "exited"
        return TailResponse(
            stream=stream,
            offset=offset,
            next_offset=offset + len(data),
            data=data,
            exited=exited,
        )

    async def read_workdir_tail(
        self, workdir: str, path: str, limit: int
    ) -> str | None:
        text = self.workdir_files.get(path)
        return None if text is None else text[-limit:]

    async def workdir_relative(self, workdir: str, path: str) -> str | None:
        resolved = contained_path(workdir, path)
        if resolved is None:
            return None
        return posixpath.relpath(resolved, posixpath.normpath(workdir))

    async def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        self.cancelled.append(job_id)
        return JobStatusResponse(job_id=job_id, state="exited", exit_code=None)

    async def delete(self, job_id: str, workdir: str) -> None:
        self.events.append("delete")
        self.deleted.append(job_id)

    async def usage(
        self, job_id: str, workdir: str, *, final: bool = False
    ) -> list[UsageSample]:
        self.events.append("usage-final" if final else "usage")
        index = min(len(self.usage_calls), len(self.usage_samples) - 1)
        self.usage_calls.append((job_id, workdir, final))
        if index < 0:
            return []
        entry = self.usage_samples[index]
        if isinstance(entry, Exception):
            raise entry
        return entry

    async def health(self) -> HealthResponse:
        self.health_calls += 1
        return self.health_response

    @property
    def shares_storage(self) -> bool:
        return self._shares_storage

    async def index(self, workdir: str, *, hash_budget: float) -> list[MirrorEntry]:
        self.index_calls += 1
        entries: list[MirrorEntry] = []
        dirs: set[str] = set()
        for path, data in self.remote_files.items():
            parent = posixpath.dirname(path)
            while parent:
                dirs.add(parent)
                parent = posixpath.dirname(parent)
            digest = None if path in self.hashless else hashlib.sha256(data).hexdigest()
            entries.append(
                MirrorEntry(
                    path=path,
                    kind="symlink" if path in self.linked else "file",
                    size=len(data),
                    mtime=0,
                    hash=digest,
                    link_target=None,
                )
            )
        entries.extend(
            MirrorEntry(
                path=d, kind="dir", size=None, mtime=0, hash=None, link_target=None
            )
            for d in sorted(dirs)
        )
        return entries

    async def fetch(
        self,
        workdir: str,
        requests: list[FetchRequest],
        store: Store,
        *,
        on_progress: Callable[[int], None] | None = None,
        discard_mismatch: bool = False,
    ) -> list[FetchOutcome]:
        self.fetched.append([r.path for r in requests])
        if self.fetch_gate is not None:
            await asyncio.wait_for(self.fetch_gate.wait(), timeout=30)
        outcomes: list[FetchOutcome] = []
        for request in requests:
            if request.path in self.omitted:
                continue
            data = self.remote_files.get(request.path)
            if data is None:
                outcomes.append(
                    FetchOutcome(path=request.path, digest=None, expected=request.hash)
                )
                continue
            if on_progress is not None:
                on_progress(len(data) // 2)
                on_progress(len(data))
            if request.path in self.unstored or (
                discard_mismatch
                and request.hash is not None
                and hashlib.sha256(data).hexdigest() != request.hash
            ):
                outcomes.append(
                    FetchOutcome(
                        path=request.path,
                        digest=hashlib.sha256(data).hexdigest(),
                        expected=request.hash,
                        stored=False,
                    )
                )
                continue
            scratch = store.tmp_dir()
            scratch.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=scratch, delete=False) as handle:
                handle.write(data)
            digest = store.put(Path(handle.name), move=True)
            outcomes.append(
                FetchOutcome(path=request.path, digest=digest, expected=request.hash)
            )
        return outcomes

    async def collect(
        self, job_id: str, workdir: str, pull: list[str] | None
    ) -> CollectResult:
        self.collected.append((job_id, workdir, pull))
        if self.on_collect is not None:
            self.on_collect()
        if isinstance(self.collect_result, Exception):
            raise self.collect_result
        return self.collect_result

    async def deliver_proposal(self, job_id: str, workdir: str) -> ProposalState:
        self.proposals.append((job_id, workdir))
        if isinstance(self.proposal_state, Exception):
            raise self.proposal_state
        return self.proposal_state


class BlockingCollectBackend(FakeComputeBackend):
    """A fake whose ``collect`` parks until ``release_collect`` is set."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.collect_entered = asyncio.Event()
        self.release_collect = asyncio.Event()

    async def collect(
        self, job_id: str, workdir: str, pull: list[str] | None
    ) -> CollectResult:
        self.collect_entered.set()
        await asyncio.wait_for(self.release_collect.wait(), timeout=30)
        return await super().collect(job_id, workdir, pull)


def install_fake_backend(fake: FakeComputeBackend) -> FakeComputeBackend:
    """Resolve every backend row to ``fake`` until the test ends.

    The fake bypasses a row's inactivity check, which lives in ``compute_backend_for``.
    """
    compute.resolver.install(lambda _row: fake)
    return fake
