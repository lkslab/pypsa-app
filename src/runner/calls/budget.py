"""Per-turn exec budget: `BudgetedExecutor` caps calls, time and output of one turn."""

import time
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass

from runner.calls.call import Call, ExecResult
from runner.calls.executor import Executor
from runner.errors import ExecBudgetError


@dataclass(frozen=True)
class TurnBudget:
    calls_per_turn: int
    call_seconds: int
    turn_seconds: int
    output_cap: int


class BudgetedExecutor:
    """Delegates to `inner` while spending one turn's `TurnBudget`."""

    def __init__(
        self,
        inner: Executor,
        budget: TurnBudget,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.pixi = inner.pixi
        self._inner = inner
        self._budget = budget
        self._clock = clock
        self._deadline = clock() + budget.turn_seconds
        self._started = 0

    async def stream(self, call: Call) -> AsyncGenerator[str | ExecResult]:
        """Refuse over-budget calls, else stream `call` with clamped limits."""
        budget = self._budget
        if self._started >= budget.calls_per_turn:
            msg = f"Exec-call budget of {budget.calls_per_turn} exhausted for this turn"
            raise ExecBudgetError(msg)
        remaining = int(self._deadline - self._clock())
        if remaining <= 0:
            msg = f"Turn time budget of {budget.turn_seconds} s exhausted"
            raise ExecBudgetError(msg)
        self._started += 1
        timeout = min(call.timeout, remaining)
        if call.job == "tool":
            timeout = min(timeout, budget.call_seconds)
        clamped = call.model_copy(
            update={
                "timeout": timeout,
                "output_cap": min(call.output_cap, budget.output_cap),
            }
        )
        async for item in self._inner.stream(clamped):
            yield item
