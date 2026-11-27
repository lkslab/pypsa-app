"""Live span stream: per-process pub/sub, fed to the console's SSE route.

No persistence - one `asyncio.Queue` per subscriber, keyed by session id. A
subscriber only ever sees spans published after it subscribed. The receiver
route calls `SpanBroker.publish` with whatever `SpanStore.ingest` just
attributed, so a whole turn (backfilled children plus the `turn` span that
triggered the backfill) reaches subscribers in one go.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections import defaultdict
from typing import TYPE_CHECKING, Any

from starlette.responses import StreamingResponse

from testbench.store import TURN_SPAN_NAME
from testbench.turns import span_summary

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from starlette.types import Receive, Scope, Send

    from testbench.otlp import SpanRecord

_PING_INTERVAL_S = 15.0

# A dev console has no backpressure story worth building: a subscriber's
# queue is bounded so a slow reader can't grow it without limit, and on
# overflow `publish` drops the oldest queued span to make room for the
# newest one - a slow subscriber loses history, never its connection.
_SUBSCRIBER_QUEUE_MAXSIZE = 256


class SpanBroker:
    """Fans out newly attributed spans to a session's live subscribers."""

    def __init__(self) -> None:
        self._queues: dict[str, list[asyncio.Queue[SpanRecord]]] = defaultdict(list)

    def publish(self, spans: list[SpanRecord]) -> None:
        """Fan out each span to every current subscriber of its session_id.

        A turn's `turn` span opens first (the earliest `start_ns` of its
        trace) but ends, and so gets attributed, last - `SpanStore.ingest`
        returns it ahead of its children. Stably resorted here so the
        children arrive first (in their existing `start_ns` order) and the
        `turn` span last, matching when the turn actually finished.
        """
        for span in sorted(spans, key=lambda span: span.name == TURN_SPAN_NAME):
            if span.session_id is None:
                continue
            for queue in self._queues.get(span.session_id, []):
                _put_dropping_oldest(queue, span)

    async def subscribe(self, session_id: str) -> AsyncGenerator[SpanRecord]:
        """Yield spans published for `session_id` from the moment of subscribing.

        Unsubscribes in `finally`: whether the generator is closed
        (`GeneratorExit`) or cancelled (`CancelledError`), the queue is
        always removed.
        """
        queue: asyncio.Queue[SpanRecord] = asyncio.Queue(
            maxsize=_SUBSCRIBER_QUEUE_MAXSIZE
        )
        self._queues[session_id].append(queue)
        try:
            while True:
                yield await queue.get()
        finally:
            self._queues[session_id].remove(queue)
            if not self._queues[session_id]:
                del self._queues[session_id]

    def subscriber_count(self, session_id: str) -> int:
        """How many live subscribers `session_id` currently has."""
        return len(self._queues.get(session_id, []))


def _put_dropping_oldest(queue: asyncio.Queue[SpanRecord], span: SpanRecord) -> None:
    """Enqueue `span`, evicting the oldest queued span first if `queue` is full."""
    try:
        queue.put_nowait(span)
    except asyncio.QueueFull:
        with contextlib.suppress(asyncio.QueueEmpty):
            queue.get_nowait()
        queue.put_nowait(span)


def _sse_bytes(event: str, data: dict[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()


async def _encode_sse(
    frames: AsyncGenerator[tuple[str, dict[str, Any]]],
) -> AsyncGenerator[bytes]:
    """Encode (event, data) frames as SSE bytes, closing `frames` on exit.

    `frames` is closed in `finally` rather than left to GC, whether this
    generator runs to exhaustion or is itself closed early (a client
    disconnect, `_LiveStreamResponse` tearing down), the frame source - a
    broker subscription, a relayed app event stream - is always released
    deterministically.
    """
    try:
        async for event, data in frames:
            yield _sse_bytes(event, data)
    finally:
        await frames.aclose()


async def _live_frames(
    broker: SpanBroker, session_id: str
) -> AsyncGenerator[tuple[str, dict[str, Any]]]:
    """SSE frames for one session: a `span` frame per newly attributed span,
    a `ping` frame every `_PING_INTERVAL_S` of silence.

    One pending `anext()` call is kept alive across a ping timeout (a timed-
    out wait never cancels it), so a quiet subscriber is only ever
    unsubscribed by its own generator closing, never by a ping.
    """
    subscription = broker.subscribe(session_id)
    pending: asyncio.Task[SpanRecord] = asyncio.ensure_future(anext(subscription))
    try:
        while True:
            done, _pending = await asyncio.wait({pending}, timeout=_PING_INTERVAL_S)
            if not done:
                yield "ping", {}
                continue
            span = pending.result()
            yield "span", span_summary(span).model_dump()
            pending = asyncio.ensure_future(anext(subscription))
    finally:
        pending.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await pending
        await subscription.aclose()


class _LiveStreamResponse(StreamingResponse):
    """SSE response whose body iterator owns its own cancellation.

    `StreamingResponse` races a disconnect-listening task against the body
    iterator to support routes that don't otherwise notice a gone client;
    our body iterator (a queue-backed generator) already reacts to
    cancellation at its own suspension point, so this skips that race and
    just lets cancelling the body iterator end the ASGI call cleanly -
    normal completion whether the client read to the end or went away.
    """

    def __init__(
        self, body_iterator: AsyncGenerator[bytes], *, media_type: str
    ) -> None:
        super().__init__(body_iterator, media_type=media_type)
        # `StreamingResponse.body_iterator` is typed as the broader
        # `AsyncIterable`, which has no `aclose` - keep our own reference to
        # the actual generator we were built with, so `__call__` can close it
        # deterministically.
        self._frames = body_iterator

    async def __call__(self, _scope: Scope, _receive: Receive, send: Send) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": self.status_code,
                "headers": self.raw_headers,
            }
        )
        try:
            # `suppress` here (rather than re-raising when the current task's
            # own `cancelling()` is non-zero) is deliberate: uvicorn's
            # graceful shutdown cancels this same task, and completing
            # normally - closing frame sent, generator unsubscribed below -
            # is the intended behaviour at shutdown, not a bug to propagate.
            # A re-raise was tried and reverted: it also fires when a test
            # or client simply stops reading (ASGITransport runs the whole
            # ASGI call in the reader's own task), which turns that ordinary
            # close into an uncaught `CancelledError` that unwinds
            # `handle_async_request` before it ever hands back a `Response`.
            with contextlib.suppress(asyncio.CancelledError):
                async for chunk in self.body_iterator:
                    await send(
                        {
                            "type": "http.response.body",
                            "body": chunk,
                            "more_body": True,
                        }
                    )
        finally:
            # A real disconnect can surface as an exception from `send`
            # (e.g. uvicorn's own disconnect error) rather than a
            # `CancelledError` landing inside the generator, so closing it
            # explicitly here - on every exit path - is what actually
            # unsubscribes, rather than leaving that to GC.
            await self._frames.aclose()
        await send({"type": "http.response.body", "body": b"", "more_body": False})
        if self.background is not None:
            await self.background()


def sse_response(
    frames: AsyncGenerator[tuple[str, dict[str, Any]]],
) -> StreamingResponse:
    """An SSE response over `frames`, owning its own cancellation.

    Shared by the live span stream and the compose/sim-reply routes,
    `_LiveStreamResponse` closes the body iterator on every exit path (normal
    completion, client disconnect), and `_encode_sse` in turn closes `frames`
    - so a relayed app `stream_events` generator is never left dangling
    either.
    """
    return _LiveStreamResponse(_encode_sse(frames), media_type="text/event-stream")


def live_stream_response(broker: SpanBroker, session_id: str) -> StreamingResponse:
    """The `GET /api/sessions/{session_id}/live` response: SSE over `broker`."""
    return sse_response(_live_frames(broker, session_id))
