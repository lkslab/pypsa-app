"""The shared wait primitives: the sync kernel and its async twin."""

import asyncio

import pytest

from tests.helpers.waiting import async_wait_for, wait_for


async def test_async_wait_for_returns_once_the_predicate_settles() -> None:
    calls = 0

    def predicate() -> str | None:
        nonlocal calls
        calls += 1
        return "ready" if calls >= 3 else None

    assert await async_wait_for(predicate, timeout=2, interval=0.01) == "ready"
    assert calls == 3


async def test_async_wait_for_yields_to_other_tasks_while_waiting() -> None:
    flag: list[bool] = []

    async def setter() -> None:
        await asyncio.sleep(0.02)
        flag.append(True)

    task = asyncio.create_task(setter())
    assert await async_wait_for(lambda: flag or None, timeout=2, interval=0.01)
    await task


async def test_async_wait_for_raises_with_the_message_at_the_deadline() -> None:
    with pytest.raises(AssertionError, match="never ready"):
        await async_wait_for(
            lambda: None, timeout=0.05, interval=0.01, message="never ready"
        )


def test_wait_for_raises_with_the_message_at_the_deadline() -> None:
    with pytest.raises(AssertionError, match="never ready"):
        wait_for(lambda: None, timeout=0.05, interval=0.01, message="never ready")
