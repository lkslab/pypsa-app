"""Poll a predicate until it settles, the kernel every bounded wait builds on."""

from __future__ import annotations

import asyncio
import inspect
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    type Message = str | Callable[[], str]


def wait_for[T](
    predicate: Callable[[], T | None],
    *,
    timeout: float,
    interval: float = 0.1,
    message: Message = "",
) -> T:
    """Poll ``predicate`` until it returns non-None, else raise at the deadline.

    ``message`` may be a callable, evaluated at the deadline to report the last
    observed state."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result is not None:
            return result
        time.sleep(interval)
    raise AssertionError(message() if callable(message) else message)


async def async_wait_for[T](
    predicate: Callable[[], T | None] | Callable[[], Awaitable[T | None]],
    *,
    timeout: float,  # noqa: ASYNC109 poll deadline, same signature as wait_for
    interval: float = 0.1,
    message: Message = "",
) -> T:
    """`wait_for` for async tests: the same poll, yielding to the loop between
    checks so the work being awaited can run. An async predicate is awaited."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if inspect.isawaitable(result):
            result = await result
        if result is not None:
            return result
        await asyncio.sleep(interval)
    raise AssertionError(message() if callable(message) else message)


def fs_clock_past(stamp_ns: int, probe: Path) -> None:
    """Block until a fresh write to ``probe`` stamps a ctime after ``stamp_ns``.

    Filesystem timestamps cannot be backdated, so a test that needs one file
    strictly newer than another touches until the filesystem clock has moved."""

    def past() -> bool | None:
        probe.touch()
        return probe.stat().st_ctime_ns > stamp_ns or None

    wait_for(past, timeout=5.0, interval=0.001, message="filesystem clock stuck")
