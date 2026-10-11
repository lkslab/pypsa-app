"""The chart render cache: an in-process LRU in front of the Redis layer.

Records are immutable once written, so a cached render never goes stale: there
is no TTL on the in-process side and eviction is capacity-based. The Redis layer
carries `settings.chart_cache_ttl` so an idle entry falls out of a shared
server's cache. The key holds the engine salt, so a compiler change never
serves an old render.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.cache import get_cache_service
from pypsa_app.backend.services.charts.spec import ENGINE_SALT, ChartSpec
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

__all__ = ["cache_key", "cached_spec"]

_MAX_ENTRIES = 256


def cache_key(
    recipe: str, params: Mapping[str, Any], record_paths: Sequence[Path]
) -> str:
    """A stable key over the engine salt, recipe, params and ordered record paths.

    `params` must already be the recipe params model's `model_dump(mode="json")`,
    so `{}` and its explicit-defaults equivalent hash alike. Dict key order never
    matters; record-path order does, since it is the order networks are drawn.
    """
    payload = [ENGINE_SALT, recipe, params, [str(p) for p in record_paths]]
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return f"chart:{digest}"


class _Lru:
    """Thread-safe in-process LRU over rendered specs."""

    def __init__(self, max_size: int) -> None:
        self._max_size = max_size
        self._store: OrderedDict[str, ChartSpec] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> ChartSpec | None:
        with self._lock:
            if key not in self._store:
                return None
            self._store.move_to_end(key)
            return self._store[key]

    def set(self, key: str, value: ChartSpec) -> None:
        with self._lock:
            self._store[key] = value
            self._store.move_to_end(key)
            if len(self._store) > self._max_size:
                self._store.popitem(last=False)


@lru_cache(maxsize=1)
def _get_lru() -> _Lru:
    return _Lru(max_size=_MAX_ENTRIES)


def cached_spec(
    recipe: str,
    params: Mapping[str, Any],
    record_paths: Sequence[Path],
    compute: Callable[[], ChartSpec],
) -> ChartSpec:
    """`compute()`'s spec, cached by `cache_key`.

    Checks the LRU, then the shared Redis cache (a no-op in local mode), and
    calls `compute` only on a miss in both. A Redis hit warms the LRU.
    """
    key = cache_key(recipe, params, record_paths)
    lru = _get_lru()

    hit = lru.get(key)
    if hit is not None:
        return hit

    cached = get_cache_service().get(key)
    if cached is not None:
        spec = ChartSpec.model_validate(cached)
        lru.set(key, spec)
        return spec

    spec = compute()
    lru.set(key, spec)
    get_cache_service().set(
        key, spec.model_dump(mode="json"), ttl=settings.chart_cache_ttl
    )
    return spec
