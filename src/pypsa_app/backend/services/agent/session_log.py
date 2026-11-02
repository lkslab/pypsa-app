"""Session-keyed frame log with memory and Redis stream implementations.

`publish` is the one door for appends outside this module's classes.
"""

import asyncio
import threading
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

import redis.asyncio as aioredis

from pypsa_app.backend.schemas.session_events import WireFrame

if TYPE_CHECKING:
    from pypsa_app.backend.settings import Settings

ZERO_ID = "0-0"
LOG_TTL = 3600
LOG_MAXLEN = 10_000


def log_order(entry_id: str) -> tuple[int, int]:
    """The sort key of a log id; compare ids through this, never as strings."""
    first, second = entry_id.split("-", 1)
    return int(first), int(second)


@dataclass(frozen=True)
class LogFrame:
    """A stored frame: its log id, the SSE event name and the JSON ``data``."""

    id: str
    event: str
    data: str


class SessionLog(Protocol):
    """Append-only, id-ordered frame log keyed by session; the log assigns ids."""

    async def append(
        self, session_id: uuid.UUID, frames: Sequence[tuple[str, str]]
    ) -> list[str]:
        """Store `(event, data)` pairs and return their ids, in order."""
        ...

    async def head(self, session_id: uuid.UUID) -> str:
        """The last id, `ZERO_ID` when the session has no frames."""
        ...

    async def read_after(self, session_id: uuid.UUID, after: str) -> list[LogFrame]:
        """Frames with id strictly greater than `after`, ascending."""
        ...

    async def wait_after(
        self,
        session_id: uuid.UUID,
        after: str,
        timeout: float,  # noqa: ASYNC109 - the blocking-read bound
    ) -> list[LogFrame]:
        """Like `read_after`, but blocks up to `timeout` seconds for a first frame."""
        ...

    async def aclose(self) -> None:
        """Release any connections."""
        ...


class MemorySessionLog:
    """Process-local log, shareable across event loops and threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._frames: dict[uuid.UUID, list[LogFrame]] = {}
        self._touched: dict[uuid.UUID, float] = {}
        # Survives eviction, so ids keep ascending across a session's idle gaps.
        self._next: dict[uuid.UUID, int] = {}
        self._waiters: dict[
            uuid.UUID, list[tuple[asyncio.AbstractEventLoop, asyncio.Event]]
        ] = {}

    async def append(
        self, session_id: uuid.UUID, frames: Sequence[tuple[str, str]]
    ) -> list[str]:
        if not frames:
            return []
        now = time.monotonic()
        with self._lock:
            for stale in [s for s, at in self._touched.items() if now - at > LOG_TTL]:
                del self._frames[stale]
                del self._touched[stale]
            stored = self._frames.setdefault(session_id, [])
            next_n = self._next.get(session_id, 0) + 1
            fresh = [
                LogFrame(f"{n}-0", event, data)
                for n, (event, data) in enumerate(frames, start=next_n)
            ]
            stored.extend(fresh)
            self._next[session_id] = next_n + len(fresh) - 1
            self._touched[session_id] = now
            waiters = self._waiters.pop(session_id, [])
        for loop, event in waiters:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                # The waiter's loop closed; its wait is gone with it.
                continue
        return [frame.id for frame in fresh]

    async def head(self, session_id: uuid.UUID) -> str:
        with self._lock:
            stored = self._frames.get(session_id)
            return stored[-1].id if stored else ZERO_ID

    def _read(self, session_id: uuid.UUID, after: str) -> list[LogFrame]:
        floor = log_order(after)
        with self._lock:
            return [
                f for f in self._frames.get(session_id, []) if log_order(f.id) > floor
            ]

    async def read_after(self, session_id: uuid.UUID, after: str) -> list[LogFrame]:
        return self._read(session_id, after)

    async def wait_after(
        self,
        session_id: uuid.UUID,
        after: str,
        timeout: float,  # noqa: ASYNC109 - the blocking-read bound
    ) -> list[LogFrame]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            event = asyncio.Event()
            waiter = (loop, event)
            # Register before reading so an append in between cannot be missed.
            with self._lock:
                self._waiters.setdefault(session_id, []).append(waiter)
            try:
                found = self._read(session_id, after)
                if found:
                    return found
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return []
                try:
                    await asyncio.wait_for(event.wait(), remaining)
                except TimeoutError:
                    return []
            finally:
                with self._lock:
                    waiters = self._waiters.get(session_id)
                    if waiters and waiter in waiters:
                        waiters.remove(waiter)
                        if not waiters:
                            del self._waiters[session_id]

    async def aclose(self) -> None:
        return None


class RedisSessionLog:
    """One Redis Stream per session, with Redis-assigned entry ids."""

    def __init__(self, url: str) -> None:
        # Any: redis-py's stream stubs are sync/async-ambiguous and unusable.
        self._client: Any = aioredis.Redis.from_url(url, decode_responses=True)

    @staticmethod
    def _key(session_id: uuid.UUID) -> str:
        return f"session-log:{session_id}"

    @staticmethod
    def _decode(raw: list[Any]) -> list[LogFrame]:
        return [
            LogFrame(id=entry_id, event=fields["event"], data=fields["data"])
            for entry_id, fields in raw
        ]

    async def append(
        self, session_id: uuid.UUID, frames: Sequence[tuple[str, str]]
    ) -> list[str]:
        if not frames:
            return []
        key = self._key(session_id)
        pipe = self._client.pipeline(transaction=False)
        for event, data in frames:
            pipe.xadd(
                key, {"event": event, "data": data}, maxlen=LOG_MAXLEN, approximate=True
            )
        pipe.expire(key, LOG_TTL)
        results = await pipe.execute()
        # The last result is `expire`'s; the rest are the xadd ids.
        return [str(entry_id) for entry_id in results[:-1]]

    async def head(self, session_id: uuid.UUID) -> str:
        raw = await self._client.xrevrange(self._key(session_id), count=1)
        return str(raw[0][0]) if raw else ZERO_ID

    async def read_after(self, session_id: uuid.UUID, after: str) -> list[LogFrame]:
        raw = await self._client.xrange(self._key(session_id), min=f"({after}")
        return self._decode(raw)

    async def wait_after(
        self,
        session_id: uuid.UUID,
        after: str,
        timeout: float,  # noqa: ASYNC109 - the blocking-read bound
    ) -> list[LogFrame]:
        found = await self.read_after(session_id, after)
        if found:
            return found
        streams = await self._client.xread(
            {self._key(session_id): after}, block=max(1, int(timeout * 1000))
        )
        if not streams:
            return []
        return self._decode(streams[0][1])

    async def aclose(self) -> None:
        await self._client.aclose()


def build_session_log(settings: "Settings") -> SessionLog:
    """Redis in server mode, where `redis_url` is required, memory in local mode."""
    if settings.redis_enabled:
        # Settings validation already requires redis_url in server mode.
        assert settings.redis_url  # noqa: S101
        return RedisSessionLog(settings.redis_url)
    return MemorySessionLog()


async def publish(
    log: SessionLog, session_id: uuid.UUID, frames: Sequence[WireFrame]
) -> list[str]:
    """Append `frames` to the session's log and return their ids, in order."""
    if not frames:
        return []
    return await log.append(
        session_id, [(frame.event, frame.model_dump_json()) for frame in frames]
    )
