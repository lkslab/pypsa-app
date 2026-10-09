"""Poll a predicate until it settles, the kernel every bounded wait builds on."""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable


def wait_for[T](
    predicate: Callable[[], T | None],
    *,
    timeout: float,
    interval: float = 0.1,
    message: str = "",
) -> T:
    """Poll ``predicate`` until it returns non-None, else raise at the deadline."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result is not None:
            return result
        time.sleep(interval)
    raise AssertionError(message)


async def async_wait_for[T](
    predicate: Callable[[], T | None],
    *,
    timeout: float,  # noqa: ASYNC109 poll deadline, same signature as wait_for
    interval: float = 0.1,
    message: str = "",
) -> T:
    """`wait_for` for async tests: the same poll, yielding to the loop between
    checks so the work being awaited can run."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result is not None:
            return result
        await asyncio.sleep(interval)
    raise AssertionError(message)
