"""Rendering a chart: the warm miss, the multi-network fan-out and the cache hit.

Local mode uses the no-op `DummyCacheService`, so an LRU miss is a true render.
The multi-network cases repeat one record path, optimistic on the page cache.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.services.charts import cache as chart_cache
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.render import render_cached
from pypsa_app.backend.services.charts.sources import statistics as statistics_source
from recordstats import StatisticsQuery, compute_statistics
from tests.benchmarks.chart_cases import BENCH_CASES, BenchCase
from tests.helpers.bench import check_budget, measure

if TYPE_CHECKING:
    from pathlib import Path

    from pypsa_app.backend.schemas.charts import ChartDefinition

pytestmark = pytest.mark.benchmark

_SCALES = ("scale", "small")
_REPEAT = {"scale": 5, "small": 20}
_HIT_REPEAT = 50
_KS = (1, 2, 4, 8)
# One network has no `network` column to facet by; the render refuses it.
_FACET_KS = tuple(k for k in _KS if k > 1)
_MULTI = next(c for c in BENCH_CASES if c.name == "statistics_bar")
# Not in BENCH_CASES: that set is one per source and form, and this is a facet of one.
_FACET = BenchCase(
    "facet_network",
    "statistics",
    "stacked_bar",
    {"metric": "optimal_capacity", "groupby": ["carrier"]},
    facet="network",
)

# `cache.redis_hit.*` is left out: it only runs with TEST_REDIS_URL, so a
# budget for it would never be enforced in the plain job.
CASE_IDS: tuple[str, ...] = tuple(
    f"{case}.{scale}"
    for scale in _SCALES
    for case in (
        *(f"render.{c.name}" for c in BENCH_CASES),
        *(f"multi.statistics_bar.{k}" for k in _KS),
        *(f"multi.facet_network.{k}" for k in _FACET_KS),
        *(f"multi.compute.{k}" for k in _KS),
        "cache.hit",
    )
)


def _definition(case: BenchCase, ids: list[str]) -> ChartDefinition:
    raw: dict[str, Any] = {
        "source": case.source,
        "form": case.form,
        "query": case.query,
        "networks": ids,
    }
    if case.facet is not None:
        raw["facet"] = case.facet
    return parse_definition(raw)


def _render(case: BenchCase, path: Path) -> Any:
    return render_cached(_definition(case, ["bench"]), [path], ["bench"])


@pytest.mark.parametrize("case", BENCH_CASES, ids=lambda c: c.name)
def test_render(case: BenchCase, record_case: tuple[str, Path]) -> None:
    scale, path = record_case
    # A refusal raises out of `measure`, so it fails instead of being timed.
    check_budget(
        measure(
            f"render.{case.name}.{scale}",
            lambda: _render(case, path),
            setup=chart_cache._get_lru.cache_clear,
            repeat=_REPEAT[scale],
        )
    )


@pytest.mark.parametrize("k", _KS)
def test_multi_render(k: int, record_case: tuple[str, Path]) -> None:
    scale, path = record_case
    ids = [f"net{i}" for i in range(k)]
    check_budget(
        measure(
            f"multi.statistics_bar.{k}.{scale}",
            lambda: render_cached(_definition(_MULTI, ids), [path] * k, ids),
            setup=chart_cache._get_lru.cache_clear,
            repeat=_REPEAT[scale],
        )
    )


def _facet_render(k: int, path: Path) -> Any:
    ids = [f"net{i}" for i in range(k)]
    return render_cached(_definition(_FACET, ids), [path] * k, ids)


@pytest.mark.parametrize("k", _FACET_KS)
def test_facet_render(k: int, record_case: tuple[str, Path]) -> None:
    scale, path = record_case
    check_budget(
        measure(
            f"multi.facet_network.{k}.{scale}",
            lambda: _facet_render(k, path),
            setup=chart_cache._get_lru.cache_clear,
            repeat=_REPEAT[scale],
        )
    )


def test_facet_computes_once(
    record_case: tuple[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Panels fan out from one frame, so 4 networks cost one compute, not 4."""
    _, path = record_case
    calls: list[int] = []

    def spy(query: Any, records: Any) -> Any:
        calls.append(len(records))
        return compute_statistics(query, records)

    monkeypatch.setattr(statistics_source, "compute_statistics", spy)
    chart_cache._get_lru.cache_clear()
    _facet_render(4, path)
    assert calls == [4]


@pytest.mark.parametrize("k", _KS)
def test_multi_compute(k: int, record_case: tuple[str, Path]) -> None:
    scale, path = record_case
    query = StatisticsQuery(networks=[f"net{i}" for i in range(k)], **_MULTI.query)
    check_budget(
        measure(
            f"multi.compute.{k}.{scale}",
            lambda: compute_statistics(query, [path] * k),
            repeat=_REPEAT[scale],
        )
    )


def test_cache_hit(record_case: tuple[str, Path]) -> None:
    scale, path = record_case
    chart_cache._get_lru.cache_clear()
    _render(_MULTI, path)
    check_budget(
        measure(
            f"cache.hit.{scale}",
            lambda: _render(_MULTI, path),
            repeat=_HIT_REPEAT,
        )
    )


@pytest.mark.skipif(
    not os.environ.get("TEST_REDIS_URL"), reason="TEST_REDIS_URL not set"
)
@pytest.mark.xdist_group("redis")
def test_redis_hit(
    record_case: tuple[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.cache import CacheService
    from pypsa_app.backend.settings import settings

    scale, path = record_case
    monkeypatch.setattr(settings, "redis_url", os.environ["TEST_REDIS_URL"])
    service = CacheService()
    monkeypatch.setattr(chart_cache, "get_cache_service", lambda: service)
    written: list[str] = []
    real_set = service.set

    def spy_set(key: str, value: Any, ttl: int) -> bool:
        written.append(key)
        return real_set(key, value, ttl)

    monkeypatch.setattr(service, "set", spy_set)
    chart_cache._get_lru.cache_clear()
    _render(_MULTI, path)
    # A swallowed Redis write would leave every timed render a full compute.
    assert written
    assert all(service.get(k) is not None for k in written)
    check_budget(
        measure(
            f"cache.redis_hit.{scale}",
            lambda: _render(_MULTI, path),
            setup=chart_cache._get_lru.cache_clear,
            repeat=_HIT_REPEAT,
        )
    )
