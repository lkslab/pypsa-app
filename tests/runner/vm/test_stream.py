"""Unit tests for the exec event pump in `runner.vm.stream`, with no VM."""

import asyncio
from collections.abc import AsyncIterator

import pytest

from runner.vm import stream as vmstream
from runner.vm.handle import VmExec
from tests.runner.vm.fake_sdk import FakeExecHandle


class _Exec(VmExec):
    """A `VmExec` over an event-less fake handle, counting `kill` calls."""

    def __init__(self) -> None:
        self.fake = FakeExecHandle([])
        super().__init__(self.fake)  # type: ignore[arg-type]

    @property
    def kill_calls(self) -> int:
        return self.fake.kill_calls


# Drives the pump and deadline drain directly, a fake line iterator standing in for `stream_events`.


async def test_exited_flag_survives_a_large_unconsumed_backlog() -> None:
    """EXITED read while a backlog sits unconsumed must still yield `timed_out=False` at the deadline, since `exited` is set when the terminal event is read."""
    outcome = vmstream.StreamOutcome()
    line_count = 300

    async def fake_events() -> AsyncIterator[str]:
        for i in range(line_count):
            yield f"line-{i}"
        outcome.exited = True
        outcome.exit_code = 0

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    handle = _Exec()
    pump = asyncio.create_task(
        vmstream.pump_events(fake_events(), queue, outcome, handle, "sbx-test")
    )
    # Unbounded queue and put_nowait, so the pump finishes with no consumer.
    await pump
    assert queue.qsize() == line_count + 1  # every line plus the sentinel
    assert outcome.exited
    assert not outcome.truncated  # well under STREAM_BACKLOG_CAP

    items = [
        item
        async for item in vmstream.drain_events_after_deadline(
            queue, handle, outcome, "sbx-test"
        )
    ]

    assert len(items) == line_count
    assert not outcome.timed_out
    assert outcome.exit_code == 0
    assert handle.kill_calls == 0


async def test_pump_exception_surfaces_to_the_stream_consumer() -> None:
    """A non-timeout exception from the event iteration reaches the caller of `stream_events_bounded`."""
    outcome = vmstream.StreamOutcome()

    async def fake_events() -> AsyncIterator[str]:
        yield "a"
        msg = "transport blew up"
        raise RuntimeError(msg)

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    handle = _Exec()
    pump = asyncio.create_task(
        vmstream.pump_events(fake_events(), queue, outcome, handle, "sbx-test")
    )
    items: list[str] = []

    async def _drain() -> None:
        async for item in vmstream.stream_events_bounded(
            queue, handle, outcome, timeout=5, vm_name="sbx-test"
        ):
            items.append(item)  # noqa: PERF401 the partial result before the raise is the point

    with pytest.raises(RuntimeError, match="transport blew up"):
        await _drain()

    assert items == ["a"]
    assert outcome.pump_error is not None
    await pump


async def test_cancel_pump_completes_promptly_against_a_slow_consumer() -> None:
    """Cancelling the pump with nobody draining the queue completes promptly instead of deadlocking.

    A bounded queue could block `put` and the `finally` sentinel, so `cancel_pump` never returned and the caller's `destroy` never ran.
    """
    outcome = vmstream.StreamOutcome()

    async def endless_events() -> AsyncIterator[str]:
        i = 0
        while True:
            yield f"line-{i}"
            i += 1
            await asyncio.sleep(0)

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    handle = _Exec()
    pump = asyncio.create_task(
        vmstream.pump_events(endless_events(), queue, outcome, handle, "sbx-test")
    )
    # Let the pump get ahead of the nonexistent consumer.
    for _ in range(50):
        await asyncio.sleep(0)

    await asyncio.wait_for(vmstream.cancel_pump(pump), timeout=1)

    assert pump.done()
    # The finally's sentinel put still landed with nobody draining.
    assert queue.qsize() >= 1


async def test_pump_kills_and_truncates_past_the_backlog_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A producer outrunning a slow consumer past `STREAM_BACKLOG_CAP` is killed by the pump and ends `truncated=True`."""
    monkeypatch.setattr(vmstream, "STREAM_BACKLOG_CAP", 10)
    outcome = vmstream.StreamOutcome()

    async def fake_events() -> AsyncIterator[str]:
        for _ in range(1000):
            yield "x" * 5

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    handle = _Exec()
    pump = asyncio.create_task(
        vmstream.pump_events(fake_events(), queue, outcome, handle, "sbx-test")
    )
    await pump

    assert outcome.truncated
    assert outcome.killed
    assert handle.kill_calls == 1
    # the pump stopped well short of producing every line
    assert queue.qsize() < 1000

    items = [
        item
        async for item in vmstream.stream_events_bounded(
            queue, handle, outcome, timeout=5, vm_name="sbx-test"
        )
    ]

    assert items  # some lines got through before the cap tripped
    assert outcome.truncated


async def test_pump_kills_and_truncates_on_a_stream_of_empty_lines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty-line stream must still trip `STREAM_BACKLOG_CAP`, so `_QUEUE_ITEM_OVERHEAD` charges per item."""
    monkeypatch.setattr(vmstream, "STREAM_BACKLOG_CAP", 100)
    outcome = vmstream.StreamOutcome()

    async def fake_events() -> AsyncIterator[str]:
        for _ in range(1000):
            yield ""

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    handle = _Exec()
    pump = asyncio.create_task(
        vmstream.pump_events(fake_events(), queue, outcome, handle, "sbx-test")
    )
    await pump

    assert outcome.truncated
    assert outcome.killed
    assert handle.kill_calls == 1
    # the pump stopped well short of producing every line
    assert queue.qsize() < 1000


async def test_pump_never_kills_on_a_normal_finish() -> None:
    """A stream that finishes normally never calls `kill`."""
    outcome = vmstream.StreamOutcome()

    async def fake_events() -> AsyncIterator[str]:
        yield "a"
        yield "b"
        outcome.exited = True
        outcome.exit_code = 0

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    handle = _Exec()
    pump = asyncio.create_task(
        vmstream.pump_events(fake_events(), queue, outcome, handle, "sbx-test")
    )

    items = [
        item
        async for item in vmstream.stream_events_bounded(
            queue, handle, outcome, timeout=5, vm_name="sbx-test"
        )
    ]

    await pump
    assert items == ["a", "b"]
    assert not outcome.truncated
    assert not outcome.timed_out
    assert handle.kill_calls == 0
