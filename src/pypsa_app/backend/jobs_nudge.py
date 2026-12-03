"""Wakeup hints for the worker loop, sent when a commit enqueues a job.

The poll of the jobs table stays the source of truth, a nudge only ends a worker's
wait early, so a lost one costs at most one claim interval. Server mode publishes on
the Redis pub/sub channel ``jobs``, local mode sets an in-process event.

A second signal, ``settings``, tells every process that a setting was written. It is
separate from the job kinds, so a worker's ``wait`` never consumes it.
"""

import asyncio
import contextlib
import logging
import threading
from collections.abc import Collection
from typing import Any, Protocol

import redis
import redis.asyncio as aioredis

from pypsa_app.backend.process_state import Holder
from pypsa_app.backend.settings import JOB_KINDS, JobKind, Settings
from pypsa_app.backend.settings import current as current_settings

logger = logging.getLogger(__name__)

CHANNEL = "jobs"
SETTINGS_CHANNEL = "settings"
# The session.info key under which an open transaction records its enqueued kinds.
PENDING_KEY = "jobs_nudge.pending"


class JobNudge(Protocol):
    """Publishes enqueued job kinds and lets a worker wait for one it serves."""

    def publish(self, kind: JobKind) -> None:
        """Nudge the workers about ``kind``. Thread-safe, never raises."""
        ...

    async def wait(
        self,
        timeout: float,  # noqa: ASYNC109 - the poll interval
        kinds: Collection[JobKind],
    ) -> None:
        """Return once a nudge for one of ``kinds`` is pending, or at the timeout.

        Every pending nudge is consumed on return; one outside ``kinds`` is dropped.
        """
        ...

    def publish_settings(self) -> None:
        """Tell every process that a setting changed. Thread-safe, never raises."""
        ...

    async def wait_settings(
        self,
        timeout: float,  # noqa: ASYNC109 - the reload interval
    ) -> bool:
        """Return True once a settings nudge arrived, False at the timeout.

        A pending nudge is consumed on return.
        """
        ...

    async def aclose(self) -> None:
        """Release any connections."""
        ...


class MemoryJobNudge:
    """Process-local nudge, published from any thread, awaited by one waiter."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: set[JobKind] = set()
        self._waiter: tuple[asyncio.AbstractEventLoop, asyncio.Event] | None = None
        self._settings_pending = False
        self._settings_waiter: (
            tuple[asyncio.AbstractEventLoop, asyncio.Event] | None
        ) = None

    @staticmethod
    def _wake(waiter: tuple[asyncio.AbstractEventLoop, asyncio.Event] | None) -> None:
        if waiter is None:
            return
        loop, event = waiter
        # The waiter's loop closed; its wait is gone with it.
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(event.set)

    def publish(self, kind: JobKind) -> None:
        with self._lock:
            self._pending.add(kind)
            waiter = self._waiter
        self._wake(waiter)

    def publish_settings(self) -> None:
        with self._lock:
            self._settings_pending = True
            waiter = self._settings_waiter
        self._wake(waiter)

    async def wait_settings(
        self,
        timeout: float,  # noqa: ASYNC109 - the reload interval
    ) -> bool:
        loop = asyncio.get_running_loop()
        event = asyncio.Event()
        # Register before taking the flag so a publish in between wakes us.
        with self._lock:
            self._settings_waiter = (loop, event)
            arrived, self._settings_pending = self._settings_pending, False
        try:
            if not arrived:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(event.wait(), timeout)
                with self._lock:
                    arrived, self._settings_pending = self._settings_pending, False
            return arrived
        finally:
            with self._lock:
                if self._settings_waiter == (loop, event):
                    self._settings_waiter = None

    async def wait(
        self,
        timeout: float,  # noqa: ASYNC109 - the poll interval
        kinds: Collection[JobKind],
    ) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            event = asyncio.Event()
            # Register before taking the pending set so a publish in between wakes us.
            with self._lock:
                self._waiter = (loop, event)
                pending, self._pending = self._pending, set()
            try:
                if pending.intersection(kinds):
                    return
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return
                try:
                    await asyncio.wait_for(event.wait(), remaining)
                except TimeoutError:
                    return
            finally:
                with self._lock:
                    if self._waiter == (loop, event):
                        self._waiter = None

    async def aclose(self) -> None:
        return None


class RedisJobNudge:
    """Publishes on the ``jobs`` and ``settings`` channels, a lazily started listener
    feeds ``wait`` and ``wait_settings``.

    A dropped subscription is logged once per outage and the listener ends, the next
    wait starts a fresh one.
    """

    def __init__(self, url: str) -> None:
        self._publisher = redis.Redis.from_url(url, decode_responses=True)
        # Any: redis-py's pub/sub stubs are sync/async-ambiguous.
        self._client: Any = aioredis.Redis.from_url(url, decode_responses=True)
        self._inner = MemoryJobNudge()
        self._listener: asyncio.Task[None] | None = None
        self._publish_failing: set[str] = set()
        self._listen_failing = False

    def _publish(self, channel: str, data: str, what: str, fallback: str) -> None:
        try:
            self._publisher.publish(channel, data)
        except Exception:
            if channel not in self._publish_failing:
                self._publish_failing.add(channel)
                logger.warning(
                    "Publishing %s failed, %s", what, fallback, exc_info=True
                )
            return
        if channel in self._publish_failing:
            self._publish_failing.discard(channel)
            logger.info("Publishing %ss works again", what)

    def publish(self, kind: JobKind) -> None:
        self._publish(CHANNEL, kind, "a job nudge", "workers fall back to the poll")

    def publish_settings(self) -> None:
        self._publish(
            SETTINGS_CHANNEL,
            "reload",
            "a settings nudge",
            "processes fall back to the periodic reload",
        )

    async def _listen(self) -> None:
        pubsub = self._client.pubsub()
        try:
            await pubsub.subscribe(CHANNEL, SETTINGS_CHANNEL)
            if self._listen_failing:
                self._listen_failing = False
                logger.info("Job nudge subscription restored")
            while True:
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=1.0
                )
                if message is None:
                    continue
                if message.get("channel") == SETTINGS_CHANNEL:
                    self._inner.publish_settings()
                elif message.get("data") in JOB_KINDS:
                    self._inner.publish(message["data"])
        except asyncio.CancelledError:
            raise
        except Exception:
            if not self._listen_failing:
                self._listen_failing = True
                logger.warning(
                    "Job nudge subscription lost, falling back to the poll",
                    exc_info=True,
                )
        finally:
            with contextlib.suppress(Exception):
                await pubsub.aclose()

    async def wait(
        self,
        timeout: float,  # noqa: ASYNC109 - the poll interval
        kinds: Collection[JobKind],
    ) -> None:
        self._ensure_listener()
        await self._inner.wait(timeout, kinds)

    async def wait_settings(
        self,
        timeout: float,  # noqa: ASYNC109 - the reload interval
    ) -> bool:
        self._ensure_listener()
        return await self._inner.wait_settings(timeout)

    def _ensure_listener(self) -> None:
        if self._listener is None or self._listener.done():
            self._listener = asyncio.create_task(self._listen())

    async def aclose(self) -> None:
        if self._listener is not None:
            self._listener.cancel()
            await asyncio.gather(self._listener, return_exceptions=True)
        await self._client.aclose()
        self._publisher.close()


def build_job_nudge(settings: Settings) -> JobNudge:
    """Redis when `redis_url` is set, memory otherwise."""
    if settings.redis_url:
        return RedisJobNudge(settings.redis_url)
    return MemoryJobNudge()


nudge: Holder[JobNudge] = Holder(lambda: build_job_nudge(current_settings()))


def current() -> JobNudge:
    """The installed nudge, built from the settings on first use."""
    return nudge.current()


def install(value: JobNudge) -> None:
    """Make this nudge the process-wide one."""
    nudge.install(value)
