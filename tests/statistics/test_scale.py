"""The scale gate: every metric over a full-year hourly record inside its budget.

The record tiles the committed PyPSA-Eur validation network to 8760 hourly
snapshots (`tests/helpers/scale_network.py`), about 280M series cells. A metric
that stops being a grouped DuckDB scan, say one that pulls series into pandas,
blows its budget here long before it would show on the small parity fixtures.

Marked `scale`, so a plain `pytest` skips it and the `Statistics scale` CI job
runs it. The first run writes the record into pytest's cache directory.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.services.statistics.engine import METRICS, compute_statistics
from pypsa_app.backend.services.statistics.query import (
    StatisticsQuery,
    StatisticsQueryError,
)
from tests.helpers.scale_network import scale_record

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.scale

# Seconds per metric: the default, and a looser budget for the composites that
# run several grouped scans and join them.
DEFAULT_BUDGET_SECONDS = 10.0
SCALE_BUDGET_SECONDS: dict[str, float] = {
    "system_cost": 20.0,
    "capacity_factor": 20.0,
    "market_value": 20.0,
    "prices": 20.0,
    "revenue": 20.0,
}

# Metrics the engine refuses at defaults on this record, as pypsa does: its
# assets carry a capital_cost but no discount_rate, so `overnight_cost` cannot
# be derived. The refusal must come back inside the budget too, since it is the
# metric's whole answer.
REFUSED_AT_DEFAULTS = {"overnight_cost"}

# Each metric is timed this many times and the fastest run is held to the
# budget: a metric that regresses to pulling series into pandas is slow on every
# repeat, a noisy shared runner usually only on some.
REPEATS = 3

CASES: list[tuple[str, dict[str, Any]]] = [
    *((metric, {}) for metric in sorted(METRICS)),
    ("energy_balance", {"filters": {"bus_carrier": "AC"}, "step": "M"}),
]


@pytest.fixture(scope="module")
def record(request: pytest.FixtureRequest) -> Path:
    cache = request.config.cache.mkdir("statistics-scale")
    return scale_record(cache)


@pytest.mark.parametrize(
    ("metric", "options"),
    CASES,
    ids=[f"{m}-{'-'.join(o) or 'default'}" for m, o in CASES],
)
def test_metric_within_budget(
    record: Path,
    metric: str,
    options: dict[str, Any],
    record_property: pytest.RecordProperty,
) -> None:
    query = StatisticsQuery(metric=metric, networks=["scale"], **options)
    timings = []
    for _ in range(REPEATS):
        started = time.perf_counter()
        if metric in REFUSED_AT_DEFAULTS and not options:
            with pytest.raises(
                StatisticsQueryError, match="cannot derive overnight_cost"
            ):
                compute_statistics(query, [record])
        else:
            compute_statistics(query, [record])
        timings.append(time.perf_counter() - started)
    elapsed = min(timings)
    record_property("seconds", round(elapsed, 2))
    budget = SCALE_BUDGET_SECONDS.get(metric, DEFAULT_BUDGET_SECONDS)
    assert elapsed < budget, f"{metric} took {elapsed:.1f}s, budget {budget:.0f}s"
