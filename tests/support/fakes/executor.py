"""`Executor` fakes: one that records every `Call`, one that is always busy, one
that holds a VM cap slot per call."""

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING, Any

from runner.calls.call import Call, ExecResult
from runner.errors import VmBusyError

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable, Sequence


class RecordingExecutor:
    """Records each `Call` whole, then streams `lines` and `result`.

    `on_run` fires when a call arrives, before the optional `delay` sleep.
    The default result is a clean exit 0.
    """

    pixi = "pixi"

    def __init__(
        self,
        *,
        result: ExecResult | None = None,
        lines: Sequence[str] = (),
        delay: float = 0.0,
        on_run: Callable[[], None] | None = None,
    ) -> None:
        self.calls: list[Call] = []
        self.result = result or ExecResult(
            stdout="", stderr="", exit_code=0, truncated=False, timed_out=False
        )
        self.lines = list(lines)
        self.delay = delay
        self.on_run = on_run

    async def stream(self, call: Call) -> AsyncGenerator[str | ExecResult]:
        self.calls.append(call)
        if self.on_run:
            self.on_run()
        if self.delay:
            await asyncio.sleep(self.delay)
        for line in self.lines:
            yield line
        yield self.result


class BusyExecutor:
    """Always raises VmBusyError, simulating admission exhaustion."""

    pixi = "pixi"

    async def stream(self, call: Call):
        raise VmBusyError("no VM slot available, try again shortly")
        yield


class HoldingExecutor:
    """Holds one `cap` slot for `hold` seconds per call, like a VM-backed executor."""

    pixi = "pixi"

    def __init__(self, cap: Any, hold: float) -> None:
        self.cap = cap
        self.hold = hold

    async def stream(self, call: Call) -> AsyncGenerator[str | ExecResult]:
        name = f"call-{uuid.uuid4().hex[:8]}"
        await self.cap.reserve(name, wait=self.cap.busy_wait, busy=VmBusyError)
        try:
            await asyncio.sleep(self.hold)
        finally:
            self.cap.release(name)
        yield ExecResult(
            stdout="", stderr="", exit_code=0, truncated=False, timed_out=False
        )
