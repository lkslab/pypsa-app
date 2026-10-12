"""A scripted `ComputeBackend` double for the run flow's lifecycle tests.

`FakeComputeBackend` walks a fixed sequence of backend responses, shared
because one flow (`tasks/run_flow.py`) drives local and HPC runs alike.
"""

from __future__ import annotations

import posixpath
import threading
import time
from typing import TYPE_CHECKING

from pypsa_app.backend.services.runs import backend_registry
from pypsa_app.backend.services.runs.compute import CollectResult, contained_path
from pypsa_app.backend.tasks import run_flow
from runner.models import HealthResponse, JobStatusResponse, TailResponse

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest

    from runner.control import Stream
    from runner.models import JobCreate

__all__ = [
    "BlockingCollectBackend",
    "FakeComputeBackend",
    "install_fake_backend",
    "wait_for_create_calls",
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

    ``collect()`` returns ``collect_result`` verbatim (default: an empty
    ``CollectResult``), mutable on the instance after construction the same
    way ``health_response`` is. An ``Exception`` instance is raised instead
    of returned, same as a ``statuses`` entry. ``on_collect``, when set, is
    called inside ``collect`` after the call is recorded and before it returns
    or raises, so a test can sleep or inspect the database mid-pull.
    """

    @property
    def study_config(self) -> dict[str, object]:
        return {}

    def __init__(
        self,
        statuses: list[JobStatusResponse | Exception] = (),  # type: ignore[assignment]
        console: list[str | Exception] = (),  # type: ignore[assignment]
        events: list[str | Exception] = (),  # type: ignore[assignment]
        health_response: HealthResponse | None = _DEFAULT_HEALTH,
        collect_result: CollectResult | Exception = CollectResult(),
    ) -> None:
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
        # Every (stream, offset) a tail call was made with, in order, so a
        # test can assert an offset actually carried forward across ticks.
        self.tail_calls: list[tuple[Stream, int]] = []
        # How many times `health()` was called, so a test can prove the flow
        # probes the backend's runtime only once per supervised run.
        self.health_calls = 0
        # Workdir-relative path -> file text, what `read_workdir_tail` serves.
        self.workdir_files: dict[str, str] = {}
        # Scheduler job id -> the workdir-relative log paths `find_job_logs` lists.
        self.job_logs: dict[str, list[str]] = {}

    def _next(self, job_id: str) -> JobStatusResponse:
        index = min(self._position, len(self._statuses) - 1)
        self._position += 1
        entry = self._statuses[index]
        if isinstance(entry, Exception):
            raise entry
        current = entry.model_copy(update={"job_id": job_id})
        self._current = current
        return current

    def create(
        self, job_id: str, spec: JobCreate, keep: list[str]
    ) -> JobStatusResponse:
        self.created.append((job_id, spec))
        self.created_keep.append(keep)
        self.created_at.append(time.monotonic())
        return self._next(job_id)

    def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        return self._next(job_id)

    def tail(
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

    def read_workdir_tail(self, workdir: str, path: str, limit: int) -> str | None:
        text = self.workdir_files.get(path)
        return None if text is None else text[-limit:]

    def find_job_logs(self, workdir: str, external_jobid: str) -> list[str]:
        return list(self.job_logs.get(external_jobid, []))

    def workdir_relative(self, workdir: str, path: str) -> str | None:
        resolved = contained_path(workdir, path)
        if resolved is None:
            return None
        return posixpath.relpath(resolved, posixpath.normpath(workdir))

    def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        self.cancelled.append(job_id)
        return JobStatusResponse(job_id=job_id, state="exited", exit_code=None)

    def delete(self, job_id: str, workdir: str) -> None:
        self.deleted.append(job_id)

    def health(self) -> HealthResponse | None:
        self.health_calls += 1
        return self.health_response

    def collect(
        self, job_id: str, workdir: str, pull: list[str] | None
    ) -> CollectResult:
        self.collected.append((job_id, workdir, pull))
        if self.on_collect is not None:
            self.on_collect()
        if isinstance(self.collect_result, Exception):
            raise self.collect_result
        return self.collect_result


class BlockingCollectBackend(FakeComputeBackend):
    """A fake whose ``collect`` parks until ``release_collect`` is set."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.collect_entered = threading.Event()
        self.release_collect = threading.Event()

    def collect(
        self, job_id: str, workdir: str, pull: list[str] | None
    ) -> CollectResult:
        self.collect_entered.set()
        if not self.release_collect.wait(timeout=30):
            msg = "collect was never released"
            raise AssertionError(msg)
        return super().collect(job_id, workdir, pull)


def install_fake_backend(
    monkeypatch: pytest.MonkeyPatch, fake: FakeComputeBackend
) -> FakeComputeBackend:
    """Patch both places a backend row resolves to a ``ComputeBackend``.

    The flow worker resolves its own backend straight from a row
    (``run_flow.compute_backend_for``); the app's registry, used by the
    cancel/delete routes and startup health probe, resolves it separately
    (``backend_registry.compute_backend_for``). A test driving both the flow
    and a route needs the same fake behind each.
    """
    monkeypatch.setattr(run_flow, "compute_backend_for", lambda _row: fake)
    monkeypatch.setattr(backend_registry, "compute_backend_for", lambda _row: fake)
    return fake


def wait_for_create_calls(
    fake: FakeComputeBackend, count: int, timeout: float = 30.0
) -> None:
    """Block until the flow's background ``create`` call has run ``count`` times.

    The deadline matches the suite's other flow waits: before ``create`` the
    flow acquires its slots through the shared Prefect server, which under
    xdist load has taken over 5s.
    """
    deadline = time.monotonic() + timeout
    while len(fake.created) < count:
        if time.monotonic() > deadline:
            msg = f"create was called {len(fake.created)} times, expected {count}"
            raise AssertionError(msg)
        time.sleep(0.02)
