"""Per-turn event log with memory and Redis stream implementations."""

import asyncio
import threading
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

import redis.asyncio as aioredis
from redis.exceptions import ResponseError

from pypsa_app.backend.schemas.turn_events import WireEvent

if TYPE_CHECKING:
    from pypsa_app.backend.settings import Settings

LOG_TTL = 3600
LOG_MAXLEN = 10_000


@dataclass(frozen=True)
class LogEntry:
    """One wire event of a turn, numbered by a per-turn sequence."""

    seq: int
    event: WireEvent


@dataclass(frozen=True)
class LogFrame:
    """A stored entry: the SSE event name and the JSON ``data`` that carries it too."""

    seq: int
    event: str
    data: str


def frame_of(entry: LogEntry) -> LogFrame:
    """Serialise ``entry`` once; the log and the SSE stream pass the result on."""
    return LogFrame(entry.seq, entry.event.event, entry.event.model_dump_json())


class TurnLog(Protocol):
    """Append-only, seq-ordered event log keyed by turn."""

    async def append(self, turn_id: uuid.UUID, entries: Sequence[LogEntry]) -> None:
        """Store entries, skipping those at or below the stored last seq."""
        ...

    async def read_after(self, turn_id: uuid.UUID, after: int) -> list[LogFrame]:
        """Entries with seq strictly greater than `after`, ascending."""
        ...

    async def wait_after(
        self,
        turn_id: uuid.UUID,
        after: int,
        timeout: float,  # noqa: ASYNC109 - the blocking-read bound
    ) -> list[LogFrame]:
        """Like `read_after`, but blocks up to `timeout` seconds for a first entry."""
        ...

    async def aclose(self) -> None:
        """Release any connections."""
        ...


class MemoryTurnLog:
    """Process-local log, shareable across event loops and threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[uuid.UUID, list[LogFrame]] = {}
        self._touched: dict[uuid.UUID, float] = {}
        self._waiters: dict[
            uuid.UUID, list[tuple[asyncio.AbstractEventLoop, asyncio.Event]]
        ] = {}

    async def append(self, turn_id: uuid.UUID, entries: Sequence[LogEntry]) -> None:
        now = time.monotonic()
        with self._lock:
            for stale in [t for t, at in self._touched.items() if now - at > LOG_TTL]:
                del self._entries[stale]
                del self._touched[stale]
            stored = self._entries.setdefault(turn_id, [])
            last = stored[-1].seq if stored else 0
            fresh = []
            for entry in entries:
                if entry.seq > last:
                    fresh.append(frame_of(entry))
                    last = entry.seq
            stored.extend(fresh)
            self._touched[turn_id] = now
            waiters = self._waiters.pop(turn_id, []) if fresh else []
        for loop, event in waiters:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                # The waiter's loop closed; its wait is gone with it.
                continue

    def _read(self, turn_id: uuid.UUID, after: int) -> list[LogFrame]:
        with self._lock:
            return [e for e in self._entries.get(turn_id, []) if e.seq > after]

    async def read_after(self, turn_id: uuid.UUID, after: int) -> list[LogFrame]:
        return self._read(turn_id, after)

    async def wait_after(
        self,
        turn_id: uuid.UUID,
        after: int,
        timeout: float,  # noqa: ASYNC109 - the blocking-read bound
    ) -> list[LogFrame]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            event = asyncio.Event()
            waiter = (loop, event)
            # Register before reading so an append in between cannot be missed.
            with self._lock:
                self._waiters.setdefault(turn_id, []).append(waiter)
            try:
                found = self._read(turn_id, after)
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
                    waiters = self._waiters.get(turn_id)
                    if waiters and waiter in waiters:
                        waiters.remove(waiter)
                        if not waiters:
                            del self._waiters[turn_id]

    async def aclose(self) -> None:
        return None


class RedisTurnLog:
    """One Redis Stream per turn, with entry id `{seq}-0`."""

    def __init__(self, url: str) -> None:
        # Any: redis-py's stream stubs are sync/async-ambiguous and unusable.
        self._client: Any = aioredis.Redis.from_url(url, decode_responses=True)

    @staticmethod
    def _key(turn_id: uuid.UUID) -> str:
        return f"turn-log:{turn_id}"

    @staticmethod
    def _decode(raw: list[Any]) -> list[LogFrame]:
        return [
            LogFrame(
                seq=int(entry_id.split("-", 1)[0]),
                event=fields["event"],
                data=fields["data"],
            )
            for entry_id, fields in raw
        ]

    async def append(self, turn_id: uuid.UUID, entries: Sequence[LogEntry]) -> None:
        if not entries:
            return
        key = self._key(turn_id)
        pipe = self._client.pipeline(transaction=False)
        for entry in entries:
            frame = frame_of(entry)
            pipe.xadd(
                key,
                {"event": frame.event, "data": frame.data},
                id=f"{entry.seq}-0",
                maxlen=LOG_MAXLEN,
                approximate=True,
            )
        pipe.expire(key, LOG_TTL)
        results = await pipe.execute(raise_on_error=False)
        for result in results:
            # An id equal to or below the stream's last is a duplicate append.
            if isinstance(result, ResponseError) and "equal or smaller" in str(result):
                continue
            if isinstance(result, Exception):
                raise result

    async def read_after(self, turn_id: uuid.UUID, after: int) -> list[LogFrame]:
        raw = await self._client.xrange(self._key(turn_id), min=f"({after}-0")
        return self._decode(raw)

    async def wait_after(
        self,
        turn_id: uuid.UUID,
        after: int,
        timeout: float,  # noqa: ASYNC109 - the blocking-read bound
    ) -> list[LogFrame]:
        found = await self.read_after(turn_id, after)
        if found:
            return found
        streams = await self._client.xread(
            {self._key(turn_id): f"{after}-0"}, block=max(1, int(timeout * 1000))
        )
        if not streams:
            return []
        return self._decode(streams[0][1])

    async def aclose(self) -> None:
        await self._client.aclose()


def build_turn_log(settings: "Settings") -> TurnLog:
    """Redis in server mode, where `redis_url` is required, memory in local mode."""
    if settings.redis_enabled:
        # Settings validation already requires redis_url in server mode.
        assert settings.redis_url  # noqa: S101
        return RedisTurnLog(settings.redis_url)
    return MemoryTurnLog()
