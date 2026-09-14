"""Sandbox admission: bounded, in-process global and per-user concurrency caps.

Two layers of `asyncio.Semaphore` gate every sandbox call: a per-user one
(lazily created, never evicted) and a global one. Single-replica, in-process
by design — the epic's stated assumption for this runtime.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from agent.executor import SandboxBusyError

_BUSY_DETAIL = "All sandbox slots are busy, retry in a moment"


class SandboxAdmission:
    def __init__(self, max_total: int, max_per_user: int, wait_seconds: float) -> None:
        self._max_per_user = max_per_user
        self._wait_seconds = wait_seconds
        self._global_semaphore = asyncio.Semaphore(max_total)
        self._user_semaphores: dict[str, asyncio.Semaphore] = {}
        self._active_total = 0
        self._active_per_user: dict[str, int] = {}

    @property
    def active_total(self) -> int:
        return self._active_total

    def active_for(self, user_id: str) -> int:
        return self._active_per_user.get(user_id, 0)

    def _user_semaphore(self, user_id: str) -> asyncio.Semaphore:
        semaphore = self._user_semaphores.get(user_id)
        if semaphore is None:
            semaphore = asyncio.Semaphore(self._max_per_user)
            self._user_semaphores[user_id] = semaphore
        return semaphore

    @asynccontextmanager
    async def slot(self, user_id: str) -> AsyncIterator[None]:
        """A held sandbox slot for `user_id`; blocks until both caps admit it.

        Raises `SandboxBusyError` if neither cap admits within `wait_seconds`.
        Whatever layer was already acquired -- by a timeout, an external
        cancellation while waiting on the second layer, or a normal exit --
        is released in the same `finally`, in reverse acquisition order.
        """
        user_semaphore = self._user_semaphore(user_id)
        acquired_user = False
        acquired_global = False
        try:
            try:
                async with asyncio.timeout(self._wait_seconds):
                    await user_semaphore.acquire()
                    acquired_user = True
                    self._active_per_user[user_id] = self.active_for(user_id) + 1

                    await self._global_semaphore.acquire()
                    acquired_global = True
                    self._active_total += 1
            except TimeoutError as e:
                raise SandboxBusyError(_BUSY_DETAIL) from e

            yield
        finally:
            if acquired_global:
                self._active_total -= 1
                self._global_semaphore.release()
            if acquired_user:
                self._active_per_user[user_id] -= 1
                user_semaphore.release()
