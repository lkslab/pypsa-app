"""A tiny benchmark harness: `measure` times a callable, `check_budget` gates it.

Timings accumulate in `TIMINGS` for the session so the benchmarks' conftest can
print a table and write `results.json`, whether or not a case passed.
"""

from __future__ import annotations

import json
import os
import platform
import statistics
import time
from dataclasses import asdict, dataclass
from importlib.metadata import version
from typing import TYPE_CHECKING

import pytest

from tests.benchmarks import budgets

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

__all__ = ["TIMINGS", "Timing", "check_budget", "measure", "write_results"]

# Percentile grid: n=20 cuts give p5..p95, so the last cut is p95.
_P95_SAMPLES = 20


@dataclass(frozen=True)
class Timing:
    """Seconds over `n` timed calls of one case; `peak_rss_mb` when measured."""

    case: str
    n: int
    p50: float
    p95: float
    min: float
    max: float
    peak_rss_mb: float | None = None


TIMINGS: list[Timing] = []


def measure(
    case: str,
    fn: Callable[[], object],
    *,
    setup: Callable[[], None] | None = None,
    warmup: int = 1,
    repeat: int,
) -> Timing:
    """Time `fn` `repeat` times after `warmup` untimed calls.

    `setup` runs before every call, warmup included, and stays outside the
    timing. With fewer than 20 samples the p95 is the max.
    """
    if repeat < 1:
        msg = "repeat must be at least 1"
        raise ValueError(msg)
    samples: list[float] = []
    for i in range(warmup + repeat):
        if setup is not None:
            setup()
        started = time.perf_counter()
        fn()
        elapsed = time.perf_counter() - started
        if i >= warmup:
            samples.append(elapsed)
    if len(samples) >= _P95_SAMPLES:
        p95 = statistics.quantiles(samples, n=20, method="inclusive")[-1]
    else:
        p95 = max(samples)
    return Timing(
        case=case,
        n=len(samples),
        p50=statistics.median(samples),
        p95=p95,
        min=min(samples),
        max=max(samples),
    )


def check_budget(timing: Timing) -> None:
    """Record `timing`, then fail when its p95 is over the case's budget.

    A case with no entry in `budgets.BUDGETS` is recorded and never fails.
    """
    TIMINGS.append(timing)
    budget = budgets.BUDGETS.get(timing.case)
    if budget is not None and timing.p95 > budget:
        pytest.fail(
            f"{timing.case}: p95 {timing.p95:.3f}s over budget {budget:.3f}s",
            pytrace=False,
        )


def write_results(path: Path) -> None:
    """Merge the session's timings into `path`, with the environment they ran in.

    `make bench` runs each module in its own session, so a case this session
    measured replaces its earlier entry and every other entry is kept.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    measured = {t.case for t in TIMINGS}
    kept = []
    if path.exists():
        kept = [
            t
            for t in json.loads(path.read_text())["timings"]
            if t["case"] not in measured
        ]
    payload = {
        "timings": kept + [asdict(t) for t in TIMINGS],
        "platform": platform.platform(),
        "cpu_count": os.cpu_count(),
        "pypsa": version("pypsa"),
        "datarecord": version("datarecord"),
    }
    path.write_text(json.dumps(payload, indent=2))
