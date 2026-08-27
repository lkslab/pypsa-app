"""In-process snakedispatch for local mode.

The vendored snakedispatch FastAPI app is mounted in the same process and driven
through httpx.ASGITransport, so a pip-installed local app runs workflows without
a separate service. The existing SnakedispatchClient is synchronous while the
transport is async-only, so one dedicated event-loop thread bridges the two.

No snakedispatch imports at module top. Importing this module must stay cheap and
safe even where the runs deps are absent. The heavy imports happen inside
start_local_snakedispatch, which only runs when runs are enabled.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import queue
import threading
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

import httpx

from pypsa_app.backend.services.snakedispatch import (
    DEFAULT_TIMEOUT,
    SnakedispatchClient,
    SnakedispatchError,
)
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Iterator
    from concurrent.futures import Future
    from pathlib import Path

logger = logging.getLogger(__name__)

LOCAL_BACKEND_NAME = "local"
LOCAL_BACKEND_URL = "local+asgi://snakedispatch"

_CLIENT_BASE_URL = "http://snakedispatch.local"
_STREAM_QUEUE_MAX = 256
_STREAM_PUT_POLL = 0.2
_STREAM_DONE = object()


@dataclass(eq=False)
class _Stream:
    """A live proxied stream, so start/stop can unblock and cancel it."""

    abandoned: threading.Event
    future: Future[None] | None = None


@dataclass
class _LocalState:
    """Live in-process snakedispatch, owned by start/stop."""

    loop: asyncio.AbstractEventLoop
    thread: threading.Thread
    store: Any
    backend: Any
    client: httpx.AsyncClient
    tasks: list[asyncio.Task[None]]
    streams: set[_Stream] = field(default_factory=set)
    streams_lock: threading.Lock = field(default_factory=threading.Lock)


_state: _LocalState | None = None


def _run_loop(loop: asyncio.AbstractEventLoop) -> None:
    asyncio.set_event_loop(loop)
    loop.run_forever()


def _bounded_put(
    chunks: queue.Queue[Any], abandoned: threading.Event, item: Any
) -> bool:
    """Put with a poll so an abandoned consumer never blocks a worker forever."""
    while not abandoned.is_set():
        try:
            chunks.put(item, timeout=_STREAM_PUT_POLL)
        except queue.Full:
            continue
        else:
            return True
    return False


def _drain_stream(
    chunks: queue.Queue[Any],
    abandoned: threading.Event,
    holder: dict[str, SnakedispatchError | None],
) -> Iterator[bytes]:
    """Yield queued chunks, then re-raise a body error rather than truncating."""
    try:
        while True:
            try:
                item = chunks.get(timeout=_STREAM_PUT_POLL)
            except queue.Empty:
                # Teardown sets abandoned and cancels the pump without a
                # sentinel, so an empty queue then means the stream is over.
                if abandoned.is_set():
                    break
                continue
            if item is _STREAM_DONE:
                break
            yield item
    finally:
        # A consumer that stops early lets the pump unblock and close.
        abandoned.set()
    if holder["error"] is not None:
        raise holder["error"]


def start_local_snakedispatch() -> None:
    """Mount the vendored snakedispatch app and start its loops in-process.

    Assembles AppState onto snakedispatch.main.app directly, bypassing the
    env-driven lifespan, then runs the gc and sync loops on a dedicated thread.
    Idempotent, a second call while already running is a no-op.
    """
    global _state  # noqa: PLW0603
    if _state is not None:
        return

    # Lazy so the module imports without the runs deps installed.
    from sse_starlette.sse import AppStatus  # noqa: PLC0415

    from snakedispatch.backends.local import LocalBackend  # noqa: PLC0415
    from snakedispatch.config import LocalConfig  # noqa: PLC0415
    from snakedispatch.config import Settings as SnkSettings  # noqa: PLC0415
    from snakedispatch.deps import AppState  # noqa: PLC0415
    from snakedispatch.main import app as sd_app  # noqa: PLC0415
    from snakedispatch.store import JobStore  # noqa: PLC0415
    from snakedispatch.tasks import gc_loop, sync_job_data_loop  # noqa: PLC0415

    data_dir = settings.data_dir_path / "snakedispatch"
    config = LocalConfig(
        scratch_dir=str(data_dir), workdir_root=str(settings.projects_path)
    )
    store = JobStore(data_dir=data_dir)
    backend = LocalBackend(config)
    snk_settings = SnkSettings(DATA_DIR=str(data_dir))

    sd_app.state.app = AppState(
        store=store,
        backend=backend,
        settings=snk_settings,
        health_cache={"backend_ok": None, "checked_at": 0.0},
        default_snakemake_args=config.default_snakemake_args,
        allowed_env_vars=config.allowed_env_vars,
    )
    store.restore_from_disk()

    # sse-starlette's shutdown flag is a process-wide class attribute. Re-arm it
    # so log streams work after a restart within the same process (tests).
    AppStatus.should_exit = False

    loop = asyncio.new_event_loop()
    thread = threading.Thread(
        target=_run_loop, args=(loop,), name="snakedispatch-loop", daemon=True
    )
    thread.start()

    async def _setup() -> tuple[httpx.AsyncClient, list[asyncio.Task[None]]]:
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=sd_app), base_url=_CLIENT_BASE_URL
        )
        tasks = [
            asyncio.create_task(
                gc_loop(store, backend, snk_settings.AUTO_CLEANUP_AFTER_HOURS)
            ),
            asyncio.create_task(
                sync_job_data_loop(store, backend, config.snkmt_db_sync_interval)
            ),
        ]
        return client, tasks

    client, tasks = asyncio.run_coroutine_threadsafe(_setup(), loop).result()
    _state = _LocalState(
        loop=loop,
        thread=thread,
        store=store,
        backend=backend,
        client=client,
        tasks=tasks,
    )
    logger.info("In-process snakedispatch started (data dir %s)", data_dir)


def stop_local_snakedispatch() -> None:
    """Tear down the loops, the loop thread, and the httpx client. Idempotent."""
    global _state  # noqa: PLW0603
    state = _state
    if state is None:
        return
    _state = None

    # Unblock and cancel in-flight proxied streams so no put or pump lingers.
    with state.streams_lock:
        streams = list(state.streams)
    for stream in streams:
        stream.abandoned.set()
        if stream.future is not None:
            stream.future.cancel()

    async def _shutdown() -> None:
        await state.client.aclose()
        # Cancel everything still on the loop (gc/sync loops, sse watchers,
        # in-flight pumps) and await it, so nothing is destroyed mid-await.
        current = asyncio.current_task()
        pending = [t for t in asyncio.all_tasks() if t is not current]
        for task in pending:
            task.cancel()
        for task in pending:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    future = asyncio.run_coroutine_threadsafe(_shutdown(), state.loop)
    with contextlib.suppress(Exception):
        future.result(timeout=10)
    state.loop.call_soon_threadsafe(state.loop.stop)
    state.thread.join(timeout=10)
    with contextlib.suppress(Exception):
        state.loop.close()
    logger.info("In-process snakedispatch stopped")


class InProcessSnakedispatchClient(SnakedispatchClient):
    """SnakedispatchClient talking to the in-process app over ASGITransport.

    Non-streaming calls run their coroutine on the loop thread and block for the
    result. Streaming calls hand chunks to a sync generator through a queue so a
    sync caller iterating it drives the async stream.
    """

    @staticmethod
    def _require_state() -> _LocalState:
        if _state is None:
            raise SnakedispatchError(503, "Local snakedispatch is not running")
        return _state

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> Any:
        state = self._require_state()

        async def _do() -> httpx.Response:
            return await state.client.request(method, path, json=json, timeout=timeout)

        # Blocks the caller until the sd loop answers. Calling this from the sd
        # loop thread itself would deadlock, but no code path does.
        response = asyncio.run_coroutine_threadsafe(_do(), state.loop).result()

        if response.status_code == HTTPStatus.NOT_FOUND:
            raise SnakedispatchError(
                HTTPStatus.NOT_FOUND, "Job not found on Snakedispatch"
            )
        if response.status_code >= HTTPStatus.BAD_REQUEST:
            detail = response.text[:500]
            raise SnakedispatchError(502, f"Snakedispatch error: {detail}")
        return response.json()

    def _proxy_stream(self, path: str) -> Iterator[bytes]:
        """Drive an async stream on the loop and drain it through a queue.

        Status is checked before the generator is returned so an HTTP error
        raises before StreamingResponse starts writing, matching the base class.
        """
        state = self._require_state()
        chunks: queue.Queue[Any] = queue.Queue(maxsize=_STREAM_QUEUE_MAX)
        ready = threading.Event()
        streaming = threading.Event()
        abandoned = threading.Event()
        holder: dict[str, SnakedispatchError | None] = {"error": None}

        async def _pump() -> None:
            # Runs on the sd loop thread. It must never call the sync client, or
            # run_coroutine_threadsafe(...).result() would deadlock on this loop.
            try:
                async with state.client.stream("GET", path, timeout=None) as response:
                    if response.status_code == HTTPStatus.NOT_FOUND:
                        holder["error"] = SnakedispatchError(
                            HTTPStatus.NOT_FOUND, "File is not available anymore"
                        )
                        return
                    if response.status_code >= HTTPStatus.BAD_REQUEST:
                        holder["error"] = SnakedispatchError(
                            502, "Snakedispatch backend is not available"
                        )
                        return
                    streaming.set()
                    ready.set()
                    async for chunk in response.aiter_bytes():
                        # Offload the blocking put so a slow consumer never
                        # stalls the loop thread and its other tasks.
                        delivered = await state.loop.run_in_executor(
                            None, _bounded_put, chunks, abandoned, chunk
                        )
                        if not delivered:
                            return
            except Exception as exc:  # noqa: BLE001
                holder["error"] = SnakedispatchError(502, str(exc))
            finally:
                ready.set()
                # The consumer is gone, so nobody would ever read the sentinel.
                if not abandoned.is_set():
                    await state.loop.run_in_executor(
                        None, _bounded_put, chunks, abandoned, _STREAM_DONE
                    )

        self._register_stream(state, abandoned, _pump())

        ready.wait()
        # A status-level failure (no body sent) raises here, before any bytes go
        # out. Once streaming began, a later body error surfaces from the drain.
        if holder["error"] is not None and not streaming.is_set():
            raise holder["error"]

        return _drain_stream(chunks, abandoned, holder)

    @staticmethod
    def _register_stream(
        state: _LocalState, abandoned: threading.Event, coro: Any
    ) -> None:
        """Schedule the pump on the loop and track it for start/stop."""
        stream = _Stream(abandoned=abandoned)
        with state.streams_lock:
            state.streams.add(stream)
        # If stop() closed the loop between _require_state and here, this raises
        # RuntimeError to the caller. Abnormal lifecycle only, not guarded.
        stream.future = asyncio.run_coroutine_threadsafe(coro, state.loop)

        def _forget(_f: Future[None]) -> None:
            with state.streams_lock:
                state.streams.discard(stream)

        stream.future.add_done_callback(_forget)

    def download_job_output_to_file(self, job_id: str, path: str, dest: Path) -> None:
        stream = self._proxy_stream(f"/jobs/{job_id}/outputs/{path}")
        with dest.open("wb") as f:
            for chunk in stream:
                f.write(chunk)
