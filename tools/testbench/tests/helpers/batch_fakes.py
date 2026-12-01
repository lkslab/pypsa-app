"""Recording Starter and version-only client shared by the runner and route tests."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path


class FakeProcess:
    def __init__(
        self,
        argv: list[str],
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        self.argv = argv
        self.cwd = cwd
        self.env = env
        self.tail = ""
        self.terminated = False
        self._exit: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    async def wait(self) -> int:
        return await asyncio.shield(self._exit)

    def terminate(self) -> None:
        self.terminated = True
        if not self._exit.done():
            self._exit.set_result(-15)

    def stderr_tail(self) -> str:
        return self.tail

    def exit(self, code: int, tail: str = "") -> None:
        self.tail = tail
        self._exit.set_result(code)


class FakeStarter:
    def __init__(self) -> None:
        self.processes: list[FakeProcess] = []
        self.started = asyncio.Event()

    async def start(
        self,
        argv: list[str],
        *,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
    ) -> FakeProcess:
        process = FakeProcess(argv, cwd, env)
        self.processes.append(process)
        self.started.set()
        return process


class VersionClient:
    def __init__(self, version: dict[str, Any] | Exception) -> None:
        self.value = version

    async def version(self) -> dict[str, Any]:
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


async def settle(predicate: Any, tries: int = 200) -> None:
    """Yield to the loop until `predicate()` holds."""
    for _ in range(tries):
        if predicate():
            return
        await asyncio.sleep(0)
    msg = "condition never held"
    raise AssertionError(msg)
