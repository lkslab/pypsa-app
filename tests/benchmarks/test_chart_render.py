"""Rendering a chart: the warm miss, the multi-network fan-out and the cache hit.

The unit suite runs local mode, so the shared cache is the no-op
`DummyCacheService` and every `render_cached` call that misses the in-process
LRU is a true render. The multi-network cases repeat one record path under
distinct network ids, which is optimistic on the page cache: a real comparison
reads k different files.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, get_args

import pytest

from agent_contract.statistics import MAX_NETWORKS
from pypsa_app.backend.services.charts import cache as chart_cache
from pypsa_app.backend.services.charts.recipes.statistics import Kind
from pypsa_app.backend.services.charts.registry import RECIPES
from pypsa_app.backend.services.charts.render import render_cached
from pypsa_app.backend.services.statistics.engine import compute_statistics
from pypsa_app.backend.services.statistics.query import StatisticsQuery
from tests.benchmarks.chart_cases import BENCH_CASES, BenchCase
from tests.helpers.bench import check_budget, measure

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.benchmark

_SCALES = ("scale", "small")
_REPEAT = {"scale": 5, "small": 20}
_HIT_REPEAT = 50
_KS = (1, 2, 4, 8)
_MULTI = next(c for c in BENCH_CASES if c.name == "statistics_bar")

# `cache.redis_hit.*` is left out: it only runs with TEST_REDIS_URL, so a
# budget for it would never be enforced in the plain job.
CASE_IDS: tuple[str, ...] = tuple(
    f"{case}.{scale}"
    for scale in _SCALES
    for case in (
        *(f"render.{c.name}" for c in BENCH_CASES),
        *(f"multi.statistics_bar.{k}" for k in _KS),
        *(f"multi.compute.{k}" for k in _KS),
        "cache.hit",
    )
)


@pytest.fixture(params=_SCALES)
def record_case(request: pytest.FixtureRequest) -> tuple[str, Path]:
    fixture = f"{request.param}_record_path"
    return request.param, request.getfixturevalue(fixture)


def _render(case: BenchCase, path: Path) -> Any:
    return render_cached(case.recipe, case.params, [path], ["bench"])


def test_every_recipe_and_kind_is_covered() -> None:
    assert {c.recipe for c in BENCH_CASES} == set(RECIPES)
    kinds = {
        c.params["kind"]
        for c in BENCH_CASES
        if c.recipe == "statistics" and "kind" in c.params
    }
    assert kinds == set(get_args(Kind))


def test_case_names_are_unique() -> None:
    names = [c.name for c in BENCH_CASES]
    assert len(names) == len(set(names))


def test_max_networks_is_the_largest_k() -> None:
    assert max(_KS) == MAX_NETWORKS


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
            lambda: render_cached(_MULTI.recipe, _MULTI.params, [path] * k, ids),
            setup=chart_cache._get_lru.cache_clear,
            repeat=_REPEAT[scale],
        )
    )


@pytest.mark.parametrize("k", _KS)
def test_multi_compute(k: int, record_case: tuple[str, Path]) -> None:
    scale, path = record_case
    params = {key: v for key, v in _MULTI.params.items() if key != "kind"}
    query = StatisticsQuery(networks=[f"net{i}" for i in range(k)], **params)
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
