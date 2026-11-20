"""A recording callback sender and background-task queue for tests."""

import inspect
from collections.abc import Callable

from pypsa_app.backend.services.runs import callback
from pypsa_app.backend.services.runs.callback import PendingCallback


class RecordingSender:
    """Records callbacks instead of sending them."""

    def __init__(self) -> None:
        self.sent: list[PendingCallback] = []
        self.awaited: list[PendingCallback] = []

    def send_pending(self, pending: PendingCallback | None) -> None:
        if pending is not None:
            self.sent.append(pending)

    async def send_async(self, pending: PendingCallback) -> None:
        self.awaited.append(pending)


def record_callbacks() -> RecordingSender:
    """Install a recording sender for the test and return it."""
    recorder = RecordingSender()
    callback.sender.install(recorder)
    return recorder


class TaskQueue:
    """A recording ``add_task`` whose queued calls run on demand."""

    def __init__(self) -> None:
        self.tasks: list[tuple[Callable[..., object], tuple[object, ...]]] = []

    def add_task(self, func: Callable[..., object], *args: object) -> None:
        self.tasks.append((func, args))

    async def run(self) -> None:
        for func, args in self.tasks:
            result = func(*args)
            if inspect.isawaitable(result):
                await result
