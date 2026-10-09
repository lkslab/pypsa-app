"""Unit tests for the per-call event pump in `runner.percall.vmstream`.

No KVM and no VM: a fake decoded-line iterator stands in for
`_stream_events` and a kill-counting handle for the SDK's `ExecHandle`. Gated
on `importorskip("microsandbox")` since the module imports it eagerly.
"""

import asyncio
from collections.abc import AsyncIterator

import pytest

pytest.importorskip("microsandbox")

import runner.percall.vmstream as vmstream


class _FakeExecHandle:
    """An event-less `ExecHandle` stand-in, counting `kill` calls so tests can
    assert whether (and how often) the pump reached for it."""

    def __init__(self, events: list[object]) -> None:
        self._events = events
        self.kill_calls = 0

    def __aiter__(self):
        return self._iter()

    async def _iter(self):
        for event in self._events:
            yield event

    async def kill(self) -> None:
        self.kill_calls += 1


# The tests below drive the event pump and the deadline-expiry drain
# directly, with a fake decoded-line iterator standing in for
# `runner.percall.vmstream._stream_events` - no VM, no handle iteration.
# They cover the pieces of `MicroVMExecutor.stream`'s byte-counter-capped
# plumbing that don't need a real exec to exercise: everything else in that
# path is `kvm`-marked in test_percall_vm_executor.py.


async def test_exited_flag_survives_a_large_unconsumed_backlog() -> None:
    """EXITED read while a large backlog sits unconsumed in the queue must
    still yield `timed_out=False` at the deadline: `exited` is set the
    instant `_stream_events` reads the terminal event, ahead of anything
    being queued or consumed, so the deadline-expiry drain must trust the
    flag rather than concluding "still running" from an empty `get_nowait`
    or from however much of the backlog it hasn't drained yet."""
    outcome = vmstream._StreamOutcome()
    line_count = 300

    async def fake_events() -> AsyncIterator[str]:
        for i in range(line_count):
            yield f"line-{i}"
        outcome.exited = True
        outcome.exit_code = 0

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    handle = _FakeExecHandle([])
    pump = asyncio.create_task(
        vmstream._pump_events(fake_events(), queue, outcome, handle, "sbx-test")
    )
    # Unbounded queue, put_nowait throughout: the pump runs to completion on
    # its own, nobody needs to drain it for it to make progress.
    await pump
    assert queue.qsize() == line_count + 1  # every line plus the sentinel
    assert outcome.exited
    assert not outcome.truncated  # well under _STREAM_BACKLOG_CAP

    items = [
        item
        async for item in vmstream._drain_events_after_deadline(
            queue, handle, outcome, "sbx-test"
        )
    ]

    assert len(items) == line_count
    assert not outcome.timed_out
    assert outcome.exit_code == 0
    assert handle.kill_calls == 0


async def test_pump_exception_surfaces_to_the_stream_consumer() -> None:
    """A non-timeout exception out of the event iteration must reach the
    caller of `_stream_events_bounded`, not vanish with the pump task or
    leave the consumer hanging until its own deadline."""
    outcome = vmstream._StreamOutcome()

    async def fake_events() -> AsyncIterator[str]:
        yield "a"
        msg = "transport blew up"
        raise RuntimeError(msg)

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    handle = _FakeExecHandle([])
    pump = asyncio.create_task(
        vmstream._pump_events(fake_events(), queue, outcome, handle, "sbx-test")
    )
    items: list[str] = []

    async def _drain() -> None:
        async for item in vmstream._stream_events_bounded(
            queue, handle, outcome, timeout=5, vm_name="sbx-test"
        ):
            items.append(item)  # noqa: PERF401 the partial result before the raise is the point

    with pytest.raises(RuntimeError, match="transport blew up"):
        await _drain()

    assert items == ["a"]
    assert outcome.pump_error is not None
    await pump


async def test_cancel_pump_completes_promptly_against_a_slow_consumer() -> None:
    """Cancelling the pump while it's still producing, with nobody draining
    the queue at all - the slowest possible consumer - must complete
    promptly instead of deadlocking.

    A bounded queue could leave the pump blocked on `put` when cancelled,
    and its `finally: await queue.put(None)` would then block forever
    behind the same full queue, so `_cancel_pump`'s `await pump` would
    never return and the `guest.destroy` right after it in the caller's
    `finally` would never run, leaking the VM. The unbounded queue and
    `put_nowait` throughout make that structurally impossible.
    """
    outcome = vmstream._StreamOutcome()

    async def endless_events() -> AsyncIterator[str]:
        i = 0
        while True:
            yield f"line-{i}"
            i += 1
            await asyncio.sleep(0)

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    handle = _FakeExecHandle([])
    pump = asyncio.create_task(
        vmstream._pump_events(endless_events(), queue, outcome, handle, "sbx-test")
    )
    # Let the pump get well ahead of the (nonexistent) consumer before
    # cancelling it, so it's genuinely mid-production rather than not yet
    # started.
    for _ in range(50):
        await asyncio.sleep(0)

    await asyncio.wait_for(vmstream._cancel_pump(pump), timeout=1)

    assert pump.done()
    # The finally's sentinel put still landed despite nobody draining -
    # the destroy path right after _cancel_pump in the caller is reachable.
    assert queue.qsize() >= 1


async def test_pump_kills_and_truncates_past_the_backlog_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A producer that outruns a slow consumer past `_STREAM_BACKLOG_CAP`
    must be killed by the pump itself and stop, instead of buffering
    unboundedly; the consumer sees the same terminal shape a genuinely
    oversized single line produces: `truncated=True`."""
    monkeypatch.setattr(vmstream, "_STREAM_BACKLOG_CAP", 10)
    outcome = vmstream._StreamOutcome()

    async def fake_events() -> AsyncIterator[str]:
        for _ in range(1000):
            yield "x" * 5

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    handle = _FakeExecHandle([])
    pump = asyncio.create_task(
        vmstream._pump_events(fake_events(), queue, outcome, handle, "sbx-test")
    )
    await pump

    assert outcome.truncated
    assert outcome.killed
    assert handle.kill_calls == 1
    # the pump stopped well short of producing every line
    assert queue.qsize() < 1000

    items = [
        item
        async for item in vmstream._stream_events_bounded(
            queue, handle, outcome, timeout=5, vm_name="sbx-test"
        )
    ]

    assert items  # some lines got through before the cap tripped
    assert outcome.truncated


async def test_pump_kills_and_truncates_on_a_stream_of_empty_lines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bare `len(line)` charge is 0 for an empty line, so a `\\n`-looping
    exec (e.g. `yes ""`) would never trip `_STREAM_BACKLOG_CAP` and the pump
    would buffer it forever; `_QUEUE_ITEM_OVERHEAD` must charge something per
    item regardless of its length, so this still gets killed and truncated
    the same way a byte-heavy backlog does."""
    monkeypatch.setattr(vmstream, "_STREAM_BACKLOG_CAP", 100)
    outcome = vmstream._StreamOutcome()

    async def fake_events() -> AsyncIterator[str]:
        for _ in range(1000):
            yield ""

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    handle = _FakeExecHandle([])
    pump = asyncio.create_task(
        vmstream._pump_events(fake_events(), queue, outcome, handle, "sbx-test")
    )
    await pump

    assert outcome.truncated
    assert outcome.killed
    assert handle.kill_calls == 1
    # the pump stopped well short of producing every line
    assert queue.qsize() < 1000


async def test_pump_never_kills_on_a_normal_finish() -> None:
    """A stream that finishes normally - EXITED read well under the backlog
    cap - must never reach for `kill`: only a timeout or a truncation does."""
    outcome = vmstream._StreamOutcome()

    async def fake_events() -> AsyncIterator[str]:
        yield "a"
        yield "b"
        outcome.exited = True
        outcome.exit_code = 0

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    handle = _FakeExecHandle([])
    pump = asyncio.create_task(
        vmstream._pump_events(fake_events(), queue, outcome, handle, "sbx-test")
    )

    items = [
        item
        async for item in vmstream._stream_events_bounded(
            queue, handle, outcome, timeout=5, vm_name="sbx-test"
        )
    ]

    await pump
    assert items == ["a", "b"]
    assert not outcome.truncated
    assert not outcome.timed_out
    assert handle.kill_calls == 0
