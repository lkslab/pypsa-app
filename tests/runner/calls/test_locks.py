import asyncio
from pathlib import Path

from runner.calls.locks import WorkdirLocks


async def test_the_same_path_gives_the_same_lock(tmp_path: Path) -> None:
    locks = WorkdirLocks()
    assert locks.lock(tmp_path) is locks.lock(tmp_path)


async def test_different_paths_give_different_locks(tmp_path: Path) -> None:
    locks = WorkdirLocks()
    assert locks.lock(tmp_path / "a") is not locks.lock(tmp_path / "b")


async def test_two_tables_share_no_lock(tmp_path: Path) -> None:
    assert WorkdirLocks().lock(tmp_path) is not WorkdirLocks().lock(tmp_path)


async def test_a_held_lock_serialises_a_second_caller(tmp_path: Path) -> None:
    locks = WorkdirLocks()
    order: list[str] = []
    entered = asyncio.Event()
    release = asyncio.Event()

    async def first() -> None:
        async with locks.lock(tmp_path):
            order.append("first in")
            entered.set()
            await release.wait()
            order.append("first out")

    async def second() -> None:
        await entered.wait()
        async with locks.lock(tmp_path):
            order.append("second in")

    tasks = [asyncio.create_task(first()), asyncio.create_task(second())]
    await entered.wait()
    await asyncio.sleep(0)
    assert order == ["first in"]
    release.set()
    await asyncio.gather(*tasks)
    assert order == ["first in", "first out", "second in"]
