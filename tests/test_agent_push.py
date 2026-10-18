"""The agent's pusher: numbering, batching, retry, acks, and the HTTP sink."""

import asyncio
import itertools
import json

import httpx
import pytest

import pypsa_app.backend.agent.push as push_module
from agent_contract.schemas import PushAck, PushBatch
from pypsa_app.backend.agent.push import HttpPushSink, Pusher, PushFailed, PushGone
from tests.helpers.agent_push import FakeSink, failing, gone


@pytest.fixture(autouse=True)
def _fast_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(push_module, "BACKOFF_START", 0.01)
    monkeypatch.setattr(push_module, "BACKOFF_CAP", 0.04)


def _pusher(sink: FakeSink, **kwargs: float) -> Pusher:
    deadline = asyncio.get_running_loop().time() + kwargs.pop("budget", 5.0)
    return Pusher(sink, window=0.01, deadline=deadline, **kwargs)


async def test_events_are_numbered_and_the_final_batch_closes_the_turn() -> None:
    sink = FakeSink()
    pusher = _pusher(sink)
    pusher.put("tool-call", {"id": "a"})
    pusher.put("tool-result", {"id": "a"})

    assert await pusher.finish("complete") is True

    assert sink.events == [(1, "tool-call"), (2, "tool-result")]
    assert sink.final == "complete"
    assert [b.final for b in sink.batches].count("complete") == 1


async def test_a_burst_shares_one_batch() -> None:
    sink = FakeSink()
    pusher = _pusher(sink)
    for i in range(5):
        pusher.put("tool-call", {"id": str(i)})
    await pusher.finish("complete")

    assert len(sink.batches) == 1
    assert [e.seq for e in sink.batches[0].events] == [1, 2, 3, 4, 5]


async def test_adjacent_text_deltas_coalesce() -> None:
    sink = FakeSink()
    pusher = _pusher(sink)
    pusher.put("text-delta", {"delta": "Good "})
    pusher.put("text-delta", {"delta": "day"})
    pusher.put("tool-call", {"id": "a"})
    pusher.put("text-delta", {"delta": "x"})
    await pusher.finish("complete")

    events = [e for b in sink.batches for e in b.events]
    assert [(e.seq, e.event) for e in events] == [
        (1, "text-delta"),
        (2, "tool-call"),
        (3, "text-delta"),
    ]
    assert events[0].data == {"delta": "Good day"}


async def test_a_sent_text_delta_is_never_merged_into() -> None:
    sink = FakeSink()
    pusher = _pusher(sink)
    pusher.put("text-delta", {"delta": "a"})
    while not sink.batches:  # noqa: ASYNC110 polling a plain list
        await asyncio.sleep(0.005)
    pusher.put("text-delta", {"delta": "b"})
    await pusher.finish("complete")

    assert sink.events == [(1, "text-delta"), (2, "text-delta")]


async def test_a_delta_arriving_while_a_batch_is_in_flight_is_not_lost() -> None:
    held: list[PushBatch] = []
    in_flight = asyncio.Event()
    release = asyncio.Event()

    class HoldingSink(FakeSink):
        async def push(self, batch: PushBatch) -> PushAck:
            held.append(batch.model_copy(deep=True))
            in_flight.set()
            await release.wait()
            return await super().push(batch)

    sink = HoldingSink()
    pusher = _pusher(sink)
    pusher.put("text-delta", {"delta": "a"})
    await asyncio.wait_for(in_flight.wait(), 1)
    pusher.put("text-delta", {"delta": "b"})
    release.set()
    assert await pusher.finish("complete")

    assert held[0].events[0].data == {"delta": "a"}
    assert sink.events == [(1, "text-delta"), (2, "text-delta")]
    assert [e.data["delta"] for e in held[-1].events] == ["b"]


async def test_a_failing_sink_is_retried_with_backoff() -> None:
    sink = FakeSink(failing(3))
    times: list[float] = []
    original = sink.push

    async def timed(batch: PushBatch) -> PushAck:
        times.append(asyncio.get_running_loop().time())
        return await original(batch)

    sink.push = timed  # type: ignore[method-assign]
    pusher = _pusher(sink)
    pusher.put("tool-call", {"id": "a"})

    assert await pusher.finish("complete") is True

    assert len(sink.batches) == 4  # three failures, then the delivery
    gaps = [b - a for a, b in itertools.pairwise(times)]
    assert gaps[0] >= 0.01
    assert gaps[1] >= 0.02
    assert gaps[2] >= 0.04


async def test_the_final_batch_is_retried_until_acked() -> None:
    sink = FakeSink()
    pusher = _pusher(sink)
    pusher.put("tool-call", {"id": "a"})
    while not sink.batches:  # noqa: ASYNC110 polling a plain list
        await asyncio.sleep(0.005)
    sent = len(sink.batches)
    sink._behavior = failing(sent + 2)

    assert await pusher.finish("error") is True

    finals = [b for b in sink.batches if b.final == "error"]
    assert len(finals) == 3


async def test_the_deadline_ends_the_retries() -> None:
    sink = FakeSink(failing(10_000))
    pusher = _pusher(sink, budget=0.15)
    pusher.put("tool-call", {"id": "a"})

    assert await pusher.finish("complete") is False
    assert not pusher.gone.is_set()


async def test_push_gone_stops_at_once_without_retries() -> None:
    sink = FakeSink(gone)
    pusher = _pusher(sink)
    pusher.put("tool-call", {"id": "a"})

    assert await pusher.finish("complete") is False

    assert len(sink.batches) == 1
    assert pusher.gone.is_set()


async def test_keepalives_are_sent_while_idle() -> None:
    sink = FakeSink()
    pusher = _pusher(sink, keepalive=0.03)
    pusher.put("tool-call", {"id": "a"})
    await asyncio.sleep(0.2)
    await pusher.aclose()

    keepalives = [b for b in sink.batches if not b.events and b.final is None]
    assert len(keepalives) >= 2


async def test_keepalives_flow_before_the_first_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(push_module, "PUSH_KEEPALIVE", 0.03)
    sink = FakeSink()
    pusher = Pusher(
        sink,
        window=0.01,
        keepalive=push_module.PUSH_KEEPALIVE,
        deadline=asyncio.get_running_loop().time() + 5,
    )
    pusher.start()
    await asyncio.sleep(0.2)
    await pusher.aclose()

    assert len([b for b in sink.batches if not b.events and b.final is None]) >= 2


async def test_a_gap_ack_resends_from_the_acked_seq() -> None:
    def behavior(batch: PushBatch, attempt: int) -> PushAck | None:
        if attempt == 1:
            return PushAck(acked_seq=1, cancel=False)
        return None

    sink = FakeSink(behavior)
    pusher = _pusher(sink)
    for i in range(3):
        pusher.put("tool-call", {"id": str(i)})

    assert await pusher.finish("complete") is True

    assert [e.seq for e in sink.batches[0].events] == [1, 2, 3]
    assert [e.seq for e in sink.batches[1].events] == [2, 3]
    assert sink.batches[-1].final == "complete"


async def test_a_lower_ack_after_acked_events_resends_them() -> None:
    """The api lost what it had acked: the pusher still holds those events."""
    state = {"lost": False}

    def behavior(batch: PushBatch, attempt: int) -> PushAck | None:
        if batch.events and batch.events[0].seq == 2 and not state["lost"]:
            state["lost"] = True
            return PushAck(acked_seq=0, cancel=False)
        return None

    sink = FakeSink(behavior)
    pusher = _pusher(sink)
    pusher.put("tool-call", {"id": "a"})
    while not sink.batches:  # noqa: ASYNC110 polling a plain list
        await asyncio.sleep(0.005)
    pusher.put("tool-call", {"id": "b"})

    assert await pusher.finish("complete") is True

    assert [e.seq for e in sink.batches[-1].events] == [1, 2]


async def test_a_cancel_ack_sets_cancelled() -> None:
    sink = FakeSink(lambda batch, attempt: PushAck(acked_seq=1, cancel=True))
    pusher = _pusher(sink)
    pusher.put("tool-call", {"id": "a"})

    await asyncio.wait_for(pusher.cancelled.wait(), 2)
    assert await pusher.finish("cancelled") is True


async def test_a_batch_carries_at_most_500_events() -> None:
    sink = FakeSink()
    pusher = _pusher(sink)
    for i in range(1200):
        pusher.put("tool-call", {"id": str(i)})
    await pusher.finish("complete")

    sizes = [len(b.events) for b in sink.batches]
    assert max(sizes) == 500
    assert sum(sizes) == 1200
    assert [b.final for b in sink.batches[:-1]] == [None] * (len(sink.batches) - 1)


async def test_finishing_with_nothing_queued_sends_an_empty_final() -> None:
    sink = FakeSink()
    pusher = _pusher(sink)

    assert await pusher.finish("cancelled") is True

    assert sink.batches[-1].events == []
    assert sink.batches[-1].final == "cancelled"


def _http_sink(handler: httpx.MockTransport) -> HttpPushSink:
    return HttpPushSink(
        "http://app/api/v1/agent/turns/m1/push", "tok", transport=handler
    )


async def test_the_http_sink_posts_the_batch_with_the_turn_token() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"acked_seq": 2, "cancel": False})

    sink = _http_sink(httpx.MockTransport(handler))
    pusher = Pusher(sink, window=0.01, deadline=asyncio.get_running_loop().time() + 5)
    pusher.put("tool-call", {"id": "a"})
    pusher.put("tool-call", {"id": "b"})
    assert await pusher.finish("complete") is True
    await sink.aclose()

    request = seen[0]
    assert request.url == "http://app/api/v1/agent/turns/m1/push"
    assert request.headers["authorization"] == "Bearer tok"
    body = json.loads(request.content)
    assert [e["seq"] for e in body["events"]] == [1, 2]


@pytest.mark.parametrize("status", [401, 403, 410])
async def test_the_http_sink_raises_gone_on_a_refusal(status: int) -> None:
    sink = _http_sink(httpx.MockTransport(lambda r: httpx.Response(status)))
    with pytest.raises(PushGone):
        await sink.push(PushBatch(events=[]))
    await sink.aclose()


@pytest.mark.parametrize("status", [500, 502, 503])
async def test_the_http_sink_raises_failed_on_a_server_error(status: int) -> None:
    sink = _http_sink(httpx.MockTransport(lambda r: httpx.Response(status)))
    with pytest.raises(PushFailed):
        await sink.push(PushBatch(events=[]))
    await sink.aclose()


async def test_the_http_sink_raises_failed_on_a_transport_error() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        msg = "down"
        raise httpx.ConnectError(msg)

    sink = _http_sink(httpx.MockTransport(boom))
    with pytest.raises(PushFailed):
        await sink.push(PushBatch(events=[]))
    await sink.aclose()
