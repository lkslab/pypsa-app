"""The per-call microVM exec event pump: draining a handle's event stream
into buffers, or into a line queue under a deadline and a backlog cap.

Split out of `runner.percall.vm` so the runtime, mount tables and VM
lifecycle there stay apart from the stream plumbing `MicroVMExecutor.run` and
`stream` drive. `_drain_events` collects a whole exec into buffers; the rest
(`_stream_events`, `_pump_events`, `_stream_events_bounded` and the deadline
drain) turn the event stream into decoded stdout lines a consumer reads off an
unbounded queue, with `_StreamOutcome` carrying the exit code and the
truncated, timed-out and killed flags back out. Like `runner.percall.vm` it
imports `microsandbox` eagerly, behind the `microvm` extra.
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass

from microsandbox import ExecEventType, ExecHandle, ExecTimeoutError, MicrosandboxError

from runner.percall.executor import (
    _DRAIN_TIMEOUT,  # the same deadline-vs-drain bound LocalExecutor.stream uses
    STREAM_LINE_CAP,
)

logger = logging.getLogger(__name__)


async def _drain_events(
    handle: ExecHandle, output_cap: int, stdout_buf: bytearray, stderr_buf: bytearray
) -> int:
    """Consume one exec's event stream into the caller's buffers.

    Returns the process's exit code, or -1 once it reports FAILED (mirroring
    a shell's convention for a signal-killed command).
    """
    async for event in handle:
        if event.event_type == ExecEventType.STDOUT:
            if event.data and len(stdout_buf) <= output_cap:
                stdout_buf.extend(event.data)
        elif event.event_type == ExecEventType.STDERR:
            if event.data and len(stderr_buf) <= output_cap:
                stderr_buf.extend(event.data)
        elif event.event_type == ExecEventType.EXITED:
            return event.code if event.code is not None else -1
        elif event.event_type == ExecEventType.FAILED:
            if event.data:
                stderr_buf.extend(event.data)
            return -1
    return -1


# Caps the pump's in-flight backlog (bytes of decoded lines it has put but
# the consumer hasn't yet read) instead of bounding the queue itself: a
# bounded queue's `put` can block the pump forever if it's cancelled while
# the queue is full, and short of that it suspends the pump at exactly the
# moment a slow consumer is most likely to be hiding an EXITED/FAILED event
# the deadline check needs to see promptly. The queue is unbounded and the
# pump only ever uses `put_nowait`; once the backlog exceeds this cap the
# pump kills the exec and stops instead of continuing to buffer output
# nobody is reading.
_STREAM_BACKLOG_CAP = STREAM_LINE_CAP

# Per-item accounting the pump adds and every consumer get site subtracts
# alongside `len(line)`, so an empty or near-empty line still charges
# something: a bare `len(line)` undercounts real memory (a stripped newline
# plus the str object's and deque node's own overhead), and a stream of
# empty lines would otherwise never trip `_STREAM_BACKLOG_CAP` at all. One
# constant so the put side and the three get sides can't drift apart.
_QUEUE_ITEM_OVERHEAD = 64


@dataclass
class _StreamOutcome:
    """Out-parameter `_stream_events`, `_pump_events` and
    `_stream_events_bounded` (together with `_drain_events_after_deadline`,
    which it calls) fill in, since an async generator can't also return a
    value the way `_drain_events` does."""

    exit_code: int = -1
    truncated: bool = False
    timed_out: bool = False
    # Set the instant `_stream_events` reads the terminal event off the
    # stream, ahead of yielding or queuing anything - so the deadline-expiry
    # check below can tell a finished exec from a running one even when the
    # corresponding queue item (or the sentinel behind it) hasn't been read
    # off the queue yet.
    exited: bool = False
    # Set when `_pump_events`'s own iteration raises anything other than the
    # exec's timeout; re-raised by the consumer once it sees the sentinel, the
    # same way an exception used to propagate straight out of the pre-queue
    # direct-`anext` read.
    pump_error: Exception | None = None
    # Bytes of decoded lines the pump has put but the consumer hasn't yet
    # processed, plus `_QUEUE_ITEM_OVERHEAD` per item: the pump adds
    # `len(line) + _QUEUE_ITEM_OVERHEAD` on each put, the consumer subtracts
    # the same on each get it processes off the queue. One event loop, so no
    # locking needed. The pump compares this against `_STREAM_BACKLOG_CAP` to
    # decide whether to keep pumping.
    in_flight: int = 0
    # Set the moment the pump has killed the exec for a backlog-cap
    # truncation, so the fallback kill-on-truncated check in `_stream_locked`
    # - which handles the separate oversized-single-line case `_stream_events`
    # detects - doesn't fire a second time for a backlog already killed here.
    killed: bool = False


async def _stream_events(
    handle: ExecHandle,
    output_cap: int,
    stderr_buf: bytearray,
    outcome: _StreamOutcome,
) -> AsyncIterator[str]:
    """Consume one exec's event stream, yielding complete decoded stdout
    lines; stderr collects into `stderr_buf` and the outcome into `outcome`.

    Mirrors `_drain_events`'s event handling, split into lines instead of a
    single buffer. A line growing past `STREAM_LINE_CAP` with no newline in
    sight sets `outcome.truncated` and stops consuming, discarding the
    oversized carry. Whatever's left in `stdout_carry` with no trailing
    newline yet (a final unflushed write) is otherwise flushed as one last
    line on the way out, matching `LocalExecutor`, whose `readline()` does
    the same at EOF.
    """
    stdout_carry = bytearray()
    async for event in handle:
        if event.event_type == ExecEventType.STDOUT:
            if not event.data:
                continue
            stdout_carry.extend(event.data)
            while True:
                idx = stdout_carry.find(b"\n")
                if idx == -1:
                    break
                yield bytes(stdout_carry[:idx]).decode(errors="replace")
                del stdout_carry[: idx + 1]
            if len(stdout_carry) > STREAM_LINE_CAP:
                outcome.truncated = True
                stdout_carry.clear()
                break
        elif event.event_type == ExecEventType.STDERR:
            if event.data and len(stderr_buf) <= output_cap:
                stderr_buf.extend(event.data)
        elif event.event_type == ExecEventType.EXITED:
            outcome.exit_code = event.code if event.code is not None else -1
            outcome.exited = True
            break
        elif event.event_type == ExecEventType.FAILED:
            if event.data:
                stderr_buf.extend(event.data)
            outcome.exit_code = -1
            outcome.exited = True
            break
    if stdout_carry:
        yield bytes(stdout_carry).decode(errors="replace")


async def _kill_after_truncation(handle: ExecHandle, vm_name: str, reason: str) -> None:
    """Best-effort kill after a truncation, backlog cap or oversized single
    line alike; the one call the pump's backlog-cap branch and
    `_stream_locked`'s fallback share."""
    try:
        await handle.kill()
    except MicrosandboxError:
        logger.warning(reason, exc_info=True, extra={"vm": vm_name})


async def _pump_events(
    events: AsyncIterator[str],
    queue: asyncio.Queue[str | None],
    outcome: _StreamOutcome,
    handle: ExecHandle,
    vm_name: str,
) -> None:
    """Drive `_stream_events` into `queue`, `None` marking the stream's end.

    Runs as its own task so the consumer can read through `asyncio.Queue.get`,
    which is safe to cancel - `asyncio.wait_for(anext(events), ...)` is not:
    cancelling into the generator on timeout closes it, so every read after
    that raised `StopAsyncIteration` instead of resuming it (the bug this
    replaces). `queue` is unbounded and every put here is `put_nowait`, so the
    pump itself never blocks - including the sentinel in the `finally` below,
    which would otherwise deadlock forever if the pump were cancelled while
    blocked on a full queue. Backpressure instead comes from
    `outcome.in_flight`, the byte counter shared with the consumer: once a put
    pushes it past `_STREAM_BACKLOG_CAP`, the exec is killed best-effort and
    the pump stops, the same outcome as a genuinely oversized single line
    inside `_stream_events`.

    A live VM exec's own timeout (same value as the caller's
    deadline) can raise `ExecTimeoutError` out of the event iteration; that's
    as authoritative a "still running" signal as this stream gets, so it sets
    `outcome.timed_out` directly rather than leaving it to the consumer to
    infer from an empty queue. Any other exception out of the iteration - a
    transport failure, say - would otherwise end this task silently, leaving
    the consumer blocked until its own deadline; instead it's recorded on
    `outcome.pump_error` for the consumer to re-raise once it reaches the
    sentinel below, so it's raised exactly once rather than also logged here.
    """
    try:
        async for line in events:
            queue.put_nowait(line)
            outcome.in_flight += len(line) + _QUEUE_ITEM_OVERHEAD
            if outcome.in_flight > _STREAM_BACKLOG_CAP:
                outcome.truncated = True
                outcome.killed = True
                await _kill_after_truncation(
                    handle,
                    vm_name,
                    "failed to kill VM exec after exceeding the stream backlog cap",
                )
                break
    except ExecTimeoutError:
        outcome.timed_out = True
    except Exception as e:  # noqa: BLE001 recorded for the consumer to re-raise once it reaches the sentinel, not logged here to avoid double-logging
        outcome.pump_error = e
    finally:
        queue.put_nowait(None)


def _raise_pump_error(outcome: _StreamOutcome) -> None:
    """Re-raise `_pump_events`'s recorded transport failure, if any, once the
    consumer reaches the sentinel behind it - the same way such a failure
    used to propagate straight out of the pre-queue direct-`anext` read."""
    if outcome.pump_error is not None:
        raise outcome.pump_error


async def _drain_events_after_deadline(
    queue: asyncio.Queue[str | None],
    handle: ExecHandle,
    outcome: _StreamOutcome,
    vm_name: str,
) -> AsyncIterator[str]:
    """Once the deadline has passed, decide whether the exec is genuinely
    still running from `outcome.exited` - set by `_stream_events` the instant
    it reads the terminal event off the stream, not by whether that event (or
    the sentinel behind it) has made it through the queue yet, so a
    slow-draining queue can't be mistaken for a still-running exec.

    `outcome.exited` true means an EXITED/FAILED event was already read ahead
    of the deadline, a normal finish; `outcome.killed` true means the pump
    already killed the exec for a backlog-cap truncation. Either way
    `outcome.timed_out` stays false, and the caller's terminal result reads
    `outcome.exit_code` in the former case. Otherwise the exec is genuinely
    still running: `outcome.timed_out` is set and it is killed best-effort
    immediately, before anything is flushed, so a chatty process is silenced
    up front rather than while the drain below is still running.

    Two flushes follow, both bounded so this can't be held open indefinitely:
    first exactly what was already queued at the moment the deadline hit -
    `queue.qsize()` snapshotted once, so a consumer pacing its reads can't
    have new puts race the drain and extend it - then, for anything still in
    flight, one absolute `_DRAIN_TIMEOUT` bound, not a fresh window per read,
    so a process still emitting output at least that often can't hold this
    open forever.
    """
    outcome.timed_out = not (outcome.exited or outcome.killed)
    if outcome.timed_out and not outcome.killed:
        try:
            await handle.kill()
        except MicrosandboxError:
            logger.warning(
                "failed to kill timed-out VM exec",
                exc_info=True,
                extra={"vm": vm_name},
            )

    for _ in range(queue.qsize()):
        try:
            item = queue.get_nowait()
        except asyncio.QueueEmpty:
            break
        if item is None:
            _raise_pump_error(outcome)
            return
        outcome.in_flight -= len(item) + _QUEUE_ITEM_OVERHEAD
        yield item

    loop = asyncio.get_running_loop()
    drain_deadline = loop.time() + _DRAIN_TIMEOUT
    while True:
        remaining = drain_deadline - loop.time()
        if remaining <= 0:
            return
        try:
            item = await asyncio.wait_for(queue.get(), timeout=remaining)
        except TimeoutError:
            return
        if item is None:
            _raise_pump_error(outcome)
            return
        outcome.in_flight -= len(item) + _QUEUE_ITEM_OVERHEAD
        yield item


async def _stream_events_bounded(
    queue: asyncio.Queue[str | None],
    handle: ExecHandle,
    outcome: _StreamOutcome,
    timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
    vm_name: str,
) -> AsyncIterator[str]:
    """Consume the pump's queue, bounded by a fixed deadline applied to each
    read separately instead of one `asyncio.timeout` spanning every yield.

    The latter arms a timer against whatever task is currently driving the
    generator, so a slow consumer working between yields would get cancelled
    instead of the VM's process (`LocalExecutor.stream` has the same
    fix, readline-by-readline). Time spent between yields still counts
    against the deadline. `timeout` bounds the exec's wall clock: at expiry
    it is killed immediately and `timed_out` is true iff it had not already
    finished; either way, whatever it had already produced is flushed next
    (`_drain_events_after_deadline`), under its own short absolute bound,
    before the caller yields the terminal result. On the sentinel, whether
    seen here or from that drain, a transport failure the pump recorded on
    `outcome.pump_error` is re-raised rather than silently ending the stream.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            async for line in _drain_events_after_deadline(
                queue, handle, outcome, vm_name
            ):
                yield line
            return
        try:
            item = await asyncio.wait_for(queue.get(), timeout=remaining)
        except TimeoutError:
            async for line in _drain_events_after_deadline(
                queue, handle, outcome, vm_name
            ):
                yield line
            return
        if item is None:
            _raise_pump_error(outcome)
            return
        outcome.in_flight -= len(item) + _QUEUE_ITEM_OVERHEAD
        yield item


async def _cancel_pump(pump: asyncio.Task[None]) -> None:
    """Cancel and await the event pump task, in the caller's cleanup path
    alongside the VM destroy it precedes.

    Belt-and-braces, not a guard against some exception reaching here:
    `_pump_events` catches every exception it can raise internally (recording
    a transport failure on `outcome.pump_error` for the consumer to re-raise,
    rather than letting it end the task), so `CancelledError` is the only
    thing `await pump` can still raise. Swallowing it is what lets
    `guest.destroy` and the shadow rmtree that follow in the same
    `finally` still run - the pump's queue is unbounded and every put is
    `put_nowait`, so this cancellation always completes promptly rather than
    hanging behind a blocked `put`.
    """
    pump.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pump
