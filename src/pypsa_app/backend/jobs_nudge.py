"""Wakeup hints for the worker loop: a commit that enqueues a job nudges the workers.

The poll of the jobs table stays the source of truth; a nudge only ends a worker's
wait early, so a lost one costs at most one claim interval. Server mode publishes on
the Redis pub/sub channel ``jobs``, local mode sets an in-process event.
"""

import asyncio
import contextlib
import logging
import threading
from collections.abc import Collection
from typing import Any, Protocol

import redis
import redis.asyncio as aioredis

from pypsa_app.backend.settings import JOB_KINDS, JobKind, Settings
from pypsa_app.backend.settings import current as current_settings

logger = logging.getLogger(__name__)

CHANNEL = "jobs"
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

    async def aclose(self) -> None:
        """Release any connections."""
        ...


class MemoryJobNudge:
    """Process-local nudge, published from any thread, awaited by one waiter."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: set[JobKind] = set()
        self._waiter: tuple[asyncio.AbstractEventLoop, asyncio.Event] | None = None

    def publish(self, kind: JobKind) -> None:
        with self._lock:
            self._pending.add(kind)
            waiter = self._waiter
        if waiter is None:
            return
        loop, event = waiter
        # The waiter's loop closed; its wait is gone with it.
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(event.set)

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
    """Publishes on the ``jobs`` channel; a lazily started listener feeds ``wait``.

    The api only publishes and never subscribes. A dropped subscription is logged once
    per outage and the listener ends, the next ``wait`` starts a fresh one.
    """

    def __init__(self, url: str) -> None:
        self._publisher = redis.Redis.from_url(url, decode_responses=True)
        # Any: redis-py's pub/sub stubs are sync/async-ambiguous.
        self._client: Any = aioredis.Redis.from_url(url, decode_responses=True)
        self._inner = MemoryJobNudge()
        self._listener: asyncio.Task[None] | None = None
        self._publish_failing = False
        self._listen_failing = False

    def publish(self, kind: JobKind) -> None:
        try:
            self._publisher.publish(CHANNEL, kind)
        except Exception:
            if not self._publish_failing:
                self._publish_failing = True
                logger.warning(
                    "Publishing a job nudge failed, workers fall back to the poll",
                    exc_info=True,
                )
            return
        if self._publish_failing:
            self._publish_failing = False
            logger.info("Publishing job nudges works again")

    async def _listen(self) -> None:
        pubsub = self._client.pubsub()
        try:
            await pubsub.subscribe(CHANNEL)
            if self._listen_failing:
                self._listen_failing = False
                logger.info("Job nudge subscription restored")
            while True:
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=1.0
                )
                if message is not None and message.get("data") in JOB_KINDS:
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
        if self._listener is None or self._listener.done():
            self._listener = asyncio.create_task(self._listen())
        await self._inner.wait(timeout, kinds)

    async def aclose(self) -> None:
        if self._listener is not None:
            self._listener.cancel()
            await asyncio.gather(self._listener, return_exceptions=True)
        await self._client.aclose()
        self._publisher.close()


def build_job_nudge(settings: Settings) -> JobNudge:
    """Redis in server mode, where `redis_url` is required, memory in local mode."""
    if settings.redis_enabled:
        # Settings validation already requires redis_url in server mode.
        assert settings.redis_url  # noqa: S101
        return RedisJobNudge(settings.redis_url)
    return MemoryJobNudge()


_installed: JobNudge | None = None


def current() -> JobNudge:
    """The installed nudge, built from the settings on first use."""
    global _installed  # noqa: PLW0603
    if _installed is None:
        _installed = build_job_nudge(current_settings())
    return _installed


def install(nudge: JobNudge) -> None:
    """Make this nudge the process-wide one."""
    global _installed  # noqa: PLW0603
    _installed = nudge
