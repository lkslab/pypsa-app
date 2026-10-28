"""The microVM exec event pump, draining a `VmExec`'s events into buffers or a line
queue."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from microsandbox import ExecEventType, ExecTimeoutError, MicrosandboxError

from runner.calls.executor import DRAIN_TIMEOUT, STREAM_LINE_CAP

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from runner.vm.handle import VmExec

logger = logging.getLogger(__name__)


# Bounds the pump's in-flight backlog instead of the queue, since a bounded
# queue's `put` can block a cancelled pump forever.
STREAM_BACKLOG_CAP = STREAM_LINE_CAP

# Per-item charge on top of `len(line)`, so a stream of empty lines still
# trips `STREAM_BACKLOG_CAP`.
_QUEUE_ITEM_OVERHEAD = 64


@dataclass
class StreamOutcome:
    """Out-parameter an async generator fills in, since it can't return a value."""

    exit_code: int = -1
    truncated: bool = False
    timed_out: bool = False
    # Set when the terminal event is read, before the queue drains.
    exited: bool = False
    # A non-timeout pump failure, re-raised by the consumer.
    pump_error: Exception | None = None
    # Bytes put but not yet consumed, plus `_QUEUE_ITEM_OVERHEAD` per item.
    in_flight: int = 0
    # The pump killed the exec for the backlog cap, so the caller must not.
    killed: bool = False


async def stream_events(
    handle: VmExec,
    output_cap: int,
    stderr_buf: bytearray,
    outcome: StreamOutcome,
    *,
    drop_past_cap: bool = False,
) -> AsyncIterator[str]:
    """Yield complete decoded stdout lines from one exec's event stream.

    Stderr collects into `stderr_buf` and the result into `outcome`. A line
    past `STREAM_LINE_CAP` with no newline sets `outcome.truncated` and stops.
    With `drop_past_cap`, stdout past `output_cap` bytes is drained unsplit.
    """
    stdout_carry = bytearray()
    drop_after = output_cap if drop_past_cap else math.inf
    sent = 0
    async for event in handle:
        if event.event_type == ExecEventType.STDOUT:
            if not event.data or sent > drop_after:
                continue
            stdout_carry.extend(event.data)
            while (idx := stdout_carry.find(b"\n")) != -1 and sent <= drop_after:
                yield bytes(stdout_carry[:idx]).decode(errors="replace")
                del stdout_carry[: idx + 1]
                sent += idx + 1
            if sent > drop_after:
                stdout_carry.clear()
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


async def kill_after_truncation(handle: VmExec, vm_name: str, reason: str) -> None:
    """Best-effort kill after a truncation, shared by the pump and the caller."""
    try:
        await handle.kill()
    except MicrosandboxError:
        logger.warning(reason, exc_info=True, extra={"vm": vm_name})


async def pump_events(
    events: AsyncIterator[str],
    queue: asyncio.Queue[str | None],
    outcome: StreamOutcome,
    handle: VmExec,
    vm_name: str,
) -> None:
    """Drive `stream_events` into `queue`, `None` marking the stream's end.

    Only `put_nowait`s, since cancelling a consumer blocked in
    `wait_for(anext(...))` closes the generator.
    """
    try:
        async for line in events:
            queue.put_nowait(line)
            outcome.in_flight += len(line) + _QUEUE_ITEM_OVERHEAD
            if outcome.in_flight > STREAM_BACKLOG_CAP:
                outcome.truncated = True
                outcome.killed = True
                await kill_after_truncation(
                    handle,
                    vm_name,
                    "failed to kill VM exec after exceeding the stream backlog cap",
                )
                break
    except ExecTimeoutError:
        outcome.timed_out = True
    except Exception as e:  # noqa: BLE001 recorded for the consumer to re-raise
        outcome.pump_error = e
    finally:
        queue.put_nowait(None)


def _raise_pump_error(outcome: StreamOutcome) -> None:
    """Re-raise the transport failure `pump_events` recorded, if any."""
    if outcome.pump_error is not None:
        raise outcome.pump_error


async def drain_events_after_deadline(
    queue: asyncio.Queue[str | None],
    handle: VmExec,
    outcome: StreamOutcome,
    vm_name: str,
) -> AsyncIterator[str]:
    """Kill the exec unless it already exited or was killed, then flush the queue under
    a bounded drain."""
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
    drain_deadline = loop.time() + DRAIN_TIMEOUT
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


async def stream_events_bounded(
    queue: asyncio.Queue[str | None],
    handle: VmExec,
    outcome: StreamOutcome,
    timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
    vm_name: str,
) -> AsyncIterator[str]:
    """Consume the pump's queue under a per-read deadline, flushing what was produced at
    expiry."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            async for line in drain_events_after_deadline(
                queue, handle, outcome, vm_name
            ):
                yield line
            return
        try:
            item = await asyncio.wait_for(queue.get(), timeout=remaining)
        except TimeoutError:
            async for line in drain_events_after_deadline(
                queue, handle, outcome, vm_name
            ):
                yield line
            return
        if item is None:
            _raise_pump_error(outcome)
            return
        outcome.in_flight -= len(item) + _QUEUE_ITEM_OVERHEAD
        yield item


async def cancel_pump(pump: asyncio.Task[None]) -> None:
    """Cancel and await the pump task, swallowing the cancellation so the
    caller's VM destroy still runs."""
    pump.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pump
