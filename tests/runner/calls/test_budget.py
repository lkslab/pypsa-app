"""Behavioral tests for the per-turn exec budget."""

import sys
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest

from runner.calls.budget import BudgetedExecutor, TurnBudget
from runner.calls.call import Call, ExecResult
from runner.calls.executor import LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.calls.runtime import CallSurface
from runner.envstore import DisabledEnvs
from runner.errors import ExecBudgetError, ExecutorError, WorkdirReadonlyError

OK = ExecResult(stdout="", stderr="", exit_code=0, truncated=False, timed_out=False)


class FakeInner:
    pixi = "fake-pixi"

    def __init__(self) -> None:
        self.calls: list[Call] = []
        self.error: Exception | None = None

    async def stream(self, call: Call) -> AsyncGenerator[str | ExecResult]:
        self.calls.append(call)
        if self.error is not None:
            raise self.error
        yield OK


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _call(job: str = "tool", timeout: int = 60, output_cap: int = 5000) -> Call:
    return Call(
        argv=["x"],
        cwd=Path("/tmp"),
        timeout=timeout,
        output_cap=output_cap,
        job=job,  # type: ignore[arg-type]
    )


BUDGET = TurnBudget(calls_per_turn=2, call_seconds=10, turn_seconds=30, output_cap=100)


async def _drain(ex: BudgetedExecutor, call: Call) -> None:
    async for _ in ex.stream(call):
        pass


def _make(budget: TurnBudget = BUDGET) -> tuple[BudgetedExecutor, FakeInner, Clock]:
    inner, clock = FakeInner(), Clock()
    return BudgetedExecutor(inner, budget, clock=clock), inner, clock


def test_pixi_mirrors_inner() -> None:
    ex, _, _ = _make()
    assert ex.pixi == "fake-pixi"


async def test_third_call_refused() -> None:
    ex, inner, _ = _make()
    await _drain(ex, _call())
    await _drain(ex, _call())
    with pytest.raises(ExecBudgetError, match="Exec-call budget of 2 exhausted"):
        await _drain(ex, _call())
    assert len(inner.calls) == 2


async def test_tool_timeout_clamped_dryrun_not() -> None:
    ex, inner, _ = _make()
    await _drain(ex, _call("tool"))
    await _drain(ex, _call("dryrun"))
    assert [c.timeout for c in inner.calls] == [10, 30]


async def test_timeout_clamped_to_remaining() -> None:
    ex, inner, clock = _make()
    clock.now += 25
    await _drain(ex, _call("tool"))
    assert inner.calls[0].timeout == 5


async def test_call_after_deadline_refused_and_not_counted() -> None:
    ex, inner, clock = _make()
    clock.now += 30
    with pytest.raises(ExecBudgetError, match="Turn time budget of 30 s exhausted"):
        await _drain(ex, _call())
    assert inner.calls == []
    clock.now -= 5
    await _drain(ex, _call())
    await _drain(ex, _call())
    assert len(inner.calls) == 2


async def test_output_cap_clamped() -> None:
    ex, inner, _ = _make()
    await _drain(ex, _call(output_cap=5000))
    await _drain(ex, _call(output_cap=50))
    assert [c.output_cap for c in inner.calls] == [100, 50]


async def test_readonly_error_passes_through() -> None:
    ex, inner, _ = _make()
    inner.error = WorkdirReadonlyError("busy")
    with pytest.raises(WorkdirReadonlyError):
        await _drain(ex, _call())


def test_budget_error_is_executor_error() -> None:
    assert issubclass(ExecBudgetError, ExecutorError)


def test_for_turn_without_budget_returns_self() -> None:
    surface = CallSurface(executor=FakeInner(), envs=DisabledEnvs())
    assert surface.for_turn() is surface


async def test_for_turn_surfaces_count_independently() -> None:
    inner = FakeInner()
    surface = CallSurface(executor=inner, envs=DisabledEnvs(), turn_budget=BUDGET)
    a, b = surface.for_turn(), surface.for_turn()
    assert a is not surface
    assert isinstance(a.executor, BudgetedExecutor)
    for s in (a, b):
        await _drain(s.executor, _call())  # type: ignore[arg-type]
        await _drain(s.executor, _call())  # type: ignore[arg-type]
    assert len(inner.calls) == 4


async def test_local_executor_env_is_exactly_given(tmp_path: Path) -> None:
    ex = LocalExecutor("pixi", WorkdirLocks(), env={"ONLY": "1"})
    call = Call(
        argv=[
            sys.executable,
            "-I",
            "-c",
            "import os; print(sorted(os.environ))",
        ],
        cwd=tmp_path,
        timeout=20,
        output_cap=1000,
    )
    lines = [i async for i in ex.stream(call) if isinstance(i, str)]
    assert "ONLY" in lines[0]
    assert "PATH" not in lines[0]
    assert "HOME" not in lines[0]
