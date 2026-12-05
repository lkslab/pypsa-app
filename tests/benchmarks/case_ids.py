"""The case ids each benchmark module times, shared with the budget bookkeeping.

`tests/backend/services/charts/test_bench_budgets.py` checks every id here has
a budget in `budgets.py`, so a test module cannot add a case without one.
"""

from __future__ import annotations

from tests.benchmarks.chart_cases import BENCH_CASES

SCALES = ("scale", "small")
KS = (1, 2, 4, 8)
# One network has no `network` column to facet by; the render refuses it.
FACET_KS = tuple(k for k in KS if k > 1)

RECORD_OPEN: tuple[str, ...] = tuple(
    f"{case}.{scale}"
    for scale in SCALES
    for case in ("open.miss", "open.hit", "open.first_views")
)
EXPORT: tuple[str, ...] = tuple(f"export.nc.{scale}" for scale in SCALES)
MAP: tuple[str, ...] = tuple(
    f"{case}.{scale}"
    for scale in SCALES
    for case in ("map.geo", "map.values.static", "map.values.stepped")
)
# `cache.redis_hit.*` is left out, it only runs with the real redis leg.
CHART_RENDER: tuple[str, ...] = tuple(
    f"{case}.{scale}"
    for scale in SCALES
    for case in (
        *(f"render.{c.name}" for c in BENCH_CASES),
        *(f"multi.statistics_bar.{k}" for k in KS),
        *(f"multi.facet_network.{k}" for k in FACET_KS),
        *(f"multi.compute.{k}" for k in KS),
        "cache.hit",
    )
)
