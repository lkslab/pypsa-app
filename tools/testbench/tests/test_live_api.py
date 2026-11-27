"""Tests for the live span stream: SSE over ASGITransport, SpanBroker pub/sub.

`httpx.ASGITransport` never returns a `Response` until the whole ASGI call
finishes, and an SSE connection here is indefinite by design - so the only
way to observe frames in a test is to run the read as a background task,
let it subscribe and see whatever gets posted, then cancel it. The route's
own response absorbs that cancellation and finishes cleanly, handing back
whatever was buffered (empty, if nothing arrived).
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from testbench.client import iter_sse
from testbench.live import SpanBroker, live_stream_response
from testbench.otlp import SpanRecord, decode_traces
from tests.helpers.otlp import turn_payload, turn_payload_split

if TYPE_CHECKING:
    from fastapi import FastAPI

    from tests.fake_app import FakeApp

_PROTOBUF = "application/x-protobuf"
_SETTLE = 0.05


def _fake_span(name: str, *, session_id: str = "s1") -> SpanRecord:
    """A minimal, already-attributed `SpanRecord` for driving `SpanBroker` directly."""
    return SpanRecord(
        span_id=name,
        trace_id="t1",
        parent_span_id=None,
        name=name,
        kind=1,
        status_code=0,
        status_message=None,
        start_ns=0,
        end_ns=1,
        attributes={},
        resource={},
        scope=None,
        session_id=session_id,
        message_id="m1",
    )


class _SendFailedError(Exception):
    """Stands in for a real disconnect surfacing as an exception from `send`."""


async def _post(http_client: httpx.AsyncClient, payload: bytes) -> None:
    response = await http_client.post(
        "/v1/traces", content=payload, headers={"content-type": _PROTOBUF}
    )
    assert response.status_code == httpx.codes.OK


async def _open_live(
    http_client: httpx.AsyncClient, session_id: str
) -> tuple[asyncio.Task[None], list[tuple[str, dict[str, Any]]]]:
    """Subscribe to `session_id`'s live stream in the background.

    Returns the reading task and the (initially empty) list it appends
    `(event, data)` frames to once the task is closed and its buffered
    response can finally be read.
    """
    frames: list[tuple[str, dict[str, Any]]] = []

    async def _read() -> None:
        async with http_client.stream(
            "GET", f"/api/sessions/{session_id}/live"
        ) as response:
            async for event, data in iter_sse(response):
                frames.append((event, data))

    task = asyncio.create_task(_read())
    await asyncio.sleep(_SETTLE)  # let the subscription register
    return task, frames


async def _close_live(task: asyncio.Task[None]) -> None:
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def test_turn_arrives_as_span_frames_last_one_turn(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app
    payload = await turn_payload("s1", "m1")
    expected_span_count = len(decode_traces(payload))
    task, frames = await _open_live(http_client, "s1")

    await _post(http_client, payload)
    await asyncio.sleep(_SETTLE)
    await _close_live(task)

    assert [event for event, _ in frames] == ["span"] * expected_span_count
    names = [data["name"] for _, data in frames]
    assert names[-1] == "turn"
    assert names.count("turn") == 1
    assert set(names) == {
        "turn",
        "invoke_agent agent",
        "chat function:fn:",
        "execute_tool add",
    }


async def test_publish_for_other_session_does_not_leak_in(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app
    task, frames = await _open_live(http_client, "s1")

    await _post(http_client, await turn_payload("s2", "m1"))
    await asyncio.sleep(_SETTLE)
    await _close_live(task)

    assert frames == []


async def test_split_turn_only_delivers_after_the_turn_span_lands(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    broker = app.state.broker
    children_payload, turn_only_payload = await turn_payload_split("s1", "m1")
    expected_span_count = len(decode_traces(children_payload)) + len(
        decode_traces(turn_only_payload)
    )

    task, frames = await _open_live(http_client, "s1")

    await _post(http_client, children_payload)
    await asyncio.sleep(_SETTLE)
    # Nothing attributed yet - peek the subscriber's own queue directly,
    # since no frame is readable through HTTP until the stream closes.
    (queue,) = broker._queues["s1"]
    assert queue.qsize() == 0

    await _post(http_client, turn_only_payload)
    await asyncio.sleep(_SETTLE)
    await _close_live(task)

    assert len(frames) == expected_span_count
    assert frames[-1][1]["name"] == "turn"


async def test_publish_drops_the_oldest_queued_span_once_a_subscriber_is_full() -> None:
    """`SpanBroker.publish` never blocks or grows a slow subscriber's queue
    without bound - past its cap it evicts the oldest queued span first."""
    broker = SpanBroker()
    queue: asyncio.Queue[SpanRecord] = asyncio.Queue(maxsize=2)
    broker._queues["s1"].append(queue)

    broker.publish([_fake_span("a"), _fake_span("b"), _fake_span("c")])

    assert queue.qsize() == 2
    assert queue.get_nowait().name == "b"
    assert queue.get_nowait().name == "c"


async def test_closing_stream_removes_subscription(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    broker = app.state.broker

    task, _frames = await _open_live(http_client, "s1")
    assert broker.subscriber_count("s1") == 1

    await _close_live(task)

    assert broker.subscriber_count("s1") == 0


async def test_send_failure_still_closes_the_body_iterator(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    """A `send` that raises (a real disconnect, not `CancelledError`) must
    still close `body_iterator` - the broker queue is removed deterministically
    instead of being left for GC to eventually finalize the abandoned
    generator.
    """
    app, _http_client, _fake = testbench_app
    broker: SpanBroker = app.state.broker
    response = live_stream_response(broker, "s1")

    async def _receive() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    async def _send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.body" and message.get("more_body"):
            raise _SendFailedError

    task = asyncio.create_task(response({"type": "http"}, _receive, _send))
    await asyncio.sleep(_SETTLE)
    assert broker.subscriber_count("s1") == 1

    broker.publish([_fake_span("turn")])

    with pytest.raises(_SendFailedError):
        await asyncio.wait_for(task, timeout=1)

    assert broker.subscriber_count("s1") == 0
