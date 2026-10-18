"""Push a turn's events to the api: numbered, batched and retried.

A `Pusher` numbers every event, coalesces adjacent text deltas, and a single
flush loop sends the unacked tail to a `PushSink` one batch at a time. The api
answers each batch with how far it holds and whether to stop; a lower ack than
expected (the api lost events) makes the next batch resend from there.
"""

import asyncio
import contextlib
import logging
from typing import Any, Literal, Protocol

import httpx

from agent_contract.schemas import PushAck, PushBatch, PushEvent

logger = logging.getLogger(__name__)

# Seconds a batch waits after its first event, so a burst of deltas shares one push.
PUSH_WINDOW = 0.075
# Idle seconds before an empty batch tells the api the turn is alive.
PUSH_KEEPALIVE = 5.0
MAX_BATCH_EVENTS = 500
BACKOFF_START = 0.25
BACKOFF_CAP = 2.0
PUSH_TIMEOUT = 10.0

_GONE_STATUSES = frozenset({401, 403, 410})

Outcome = Literal["complete", "error", "cancelled"]


class PushGone(Exception):  # noqa: N818 a signal, not an error
    """The api refuses this turn for good (401, 403 or 410)."""


class PushFailed(Exception):  # noqa: N818 a transient failure the pusher retries
    """The push did not land: a transport error or a 5xx."""


class PushSink(Protocol):
    async def push(self, batch: PushBatch) -> PushAck:
        """Deliver `batch`. Raises `PushGone` to stop, `PushFailed` to retry."""
        ...


class HttpPushSink:
    """Pushes batches to a job's push URL with its scoped token."""

    def __init__(
        self,
        url: str,
        token: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = url
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=PUSH_TIMEOUT,
            headers={"Authorization": f"Bearer {token}"},
        )

    async def push(self, batch: PushBatch) -> PushAck:
        try:
            response = await self._client.post(
                self._url,
                json=batch.model_dump(mode="json"),
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError as e:
            msg = f"push transport error: {type(e).__name__}"
            raise PushFailed(msg) from e
        if response.status_code in _GONE_STATUSES:
            msg = f"push refused with {response.status_code}"
            raise PushGone(msg)
        if response.status_code >= httpx.codes.BAD_REQUEST:
            msg = f"push answered {response.status_code}"
            raise PushFailed(msg)
        try:
            return PushAck.model_validate(response.json())
        except ValueError as e:
            msg = "push answered a malformed ack"
            raise PushFailed(msg) from e

    async def aclose(self) -> None:
        await self._client.aclose()


class Pusher:
    """Numbers a turn's events and delivers them to `sink` until `deadline`.

    `deadline` is an absolute `loop.time()`. `cancelled` is set when an ack
    asks to stop; `gone` when the sink refused the turn for good.
    """

    def __init__(
        self,
        sink: PushSink,
        *,
        window: float = PUSH_WINDOW,
        keepalive: float = PUSH_KEEPALIVE,
        deadline: float,
    ) -> None:
        self._sink = sink
        self._window = window
        self._keepalive = keepalive
        self._deadline = deadline
        self._events: list[PushEvent] = []
        # Highest seq any batch has been built with, set before the push
        # awaits, so text merges only above it, never into an in-flight event.
        self._sent_max = 0
        self._acked = 0
        self._ready_at: float | None = None
        self._final: Outcome | None = None
        self._final_sent = False
        self._wake = asyncio.Event()
        self._finished: asyncio.Future[bool] | None = None
        self._task: asyncio.Task[None] | None = None
        self.cancelled = asyncio.Event()
        self.gone = asyncio.Event()

    @property
    def deadline(self) -> float:
        """The absolute `loop.time()` past which delivery gives up."""
        return self._deadline

    def put(self, event: str, data: dict[str, Any]) -> None:
        """Queue the next numbered event, merging adjacent text deltas."""
        last = self._events[-1] if self._events else None
        if (
            last is not None
            and event == "text-delta"
            and last.event == "text-delta"
            and last.seq > self._sent_max
            and set(data) == {"delta"} == set(last.data)
        ):
            last.data = {"delta": last.data["delta"] + data["delta"]}
            return
        self._events.append(
            PushEvent(seq=len(self._events) + 1, event=event, data=dict(data))
        )
        if self._ready_at is None:
            self._ready_at = asyncio.get_running_loop().time() + self._window
        self._ensure_started()
        self._wake.set()

    def start(self) -> None:
        """Start the flush loop now, so keepalives flow before the first event."""
        self._ensure_started()

    def _ensure_started(self) -> None:
        if self._task is None:
            self._finished = asyncio.get_running_loop().create_future()
            self._task = asyncio.create_task(self._run())

    async def finish(self, outcome: Outcome) -> bool:
        """Flush the rest with `final=outcome`. True once fully acked."""
        self._final = outcome
        self._ensure_started()
        self._wake.set()
        assert self._finished is not None  # noqa: S101 set by _ensure_started
        # Shielded: cancelling the caller must not cancel the loop's result.
        return await asyncio.shield(self._finished)

    async def aclose(self) -> None:
        """Stop the flush loop without a terminal push."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    def _unacked(self) -> list[PushEvent]:
        return self._events[self._acked : self._acked + MAX_BATCH_EVENTS]

    def _has_unacked(self) -> bool:
        return self._acked < len(self._events)

    async def _wait(self, seconds: float | None) -> bool:
        """Wait for a wake-up, False on timeout."""
        try:
            await asyncio.wait_for(self._wake.wait(), seconds)
        except TimeoutError:
            return False
        self._wake.clear()
        return True

    async def _run(self) -> None:
        assert self._finished is not None  # noqa: S101 set before the task starts
        loop = asyncio.get_running_loop()
        try:
            while True:
                if self._has_unacked() and self._final is None:
                    delay = (
                        0.0
                        if self._ready_at is None
                        else max(0.0, self._ready_at - loop.time())
                    )
                    if delay and await self._wait(delay):
                        continue
                elif not self._has_unacked() and self._final is None:
                    if await self._wait(self._keepalive):
                        continue
                    # Idle, so the empty batch goes out as a keepalive.
                if not await self._send_one(loop):
                    self._settle(delivered=False)
                    return
                if (
                    self._final is not None
                    and self._acked >= len(self._events)
                    and self._final_sent
                ):
                    self._settle(delivered=True)
                    return
        except BaseException:
            self._settle(delivered=False)
            raise

    def _settle(self, *, delivered: bool) -> None:
        assert self._finished is not None  # noqa: S101 set before the task starts
        if not self._finished.done():
            self._finished.set_result(delivered)

    async def _send_one(self, loop: asyncio.AbstractEventLoop) -> bool:
        """One batch, retried until acked, False when the turn is lost."""
        backoff = BACKOFF_START
        while True:
            events = self._unacked()
            closing = self._final is not None and (
                self._acked + len(events) >= len(self._events)
            )
            if events:
                self._sent_max = max(self._sent_max, events[-1].seq)
            batch = PushBatch(events=events, final=self._final if closing else None)
            try:
                ack = await self._sink.push(batch)
            except PushGone:
                self.gone.set()
                return False
            except PushFailed:
                if loop.time() + backoff >= self._deadline:
                    logger.warning("Push deadline passed, giving up")
                    return False
                logger.debug("Push failed, retrying", exc_info=True)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, BACKOFF_CAP)
                continue
            self._acked = min(max(ack.acked_seq, 0), len(self._events))
            if ack.cancel:
                self.cancelled.set()
            self._final_sent = closing and batch.final is not None
            self._ready_at = loop.time() if self._has_unacked() else None
            return True
