"""The plot render cache: an in-process LRU in front of the Redis layer.

A render is cached under the record's version, so a reconverted record misses
and never serves a stale render. There is no TTL on the in-process side and
eviction is purely capacity-based.
The Redis layer (`cache.get_cache_service`) still carries `settings.plot_cache_ttl`
so a long-idle entry eventually falls out of a shared server's cache.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections import OrderedDict
from functools import lru_cache
from typing import TYPE_CHECKING, Any, cast

from pypsa_app.backend.cache import get_cache_service
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from pypsa_app.backend.services.plots.base import RenderResult

__all__ = ["cache_key", "cached_render"]

logger = logging.getLogger(__name__)

_MAX_ENTRIES = 256


def cache_key(
    record_path: Path,
    version: str,
    kind: str,
    normalized_params: Mapping[str, Any],
) -> str:
    """A stable key over the record, its version, the kind and its normalized params.

    `version` changes whenever the record is rewritten, so a reconversion
    never serves a render of the old content.

    `normalized_params` must already be the params model's own
    `model_dump(mode="json")`, so `{}` and its explicit-defaults equivalent
    hash to the same key.
    """
    payload = {
        "path": str(record_path),
        "version": version,
        "kind": kind,
        "params": normalized_params,
    }
    digest = hashlib.md5(  # noqa: S324 - cache key, not a security boundary
        json.dumps(payload, sort_keys=True).encode()
    ).hexdigest()[:16]
    return f"plot:{digest}"


class _PlotLru:
    """Thread-safe in-process LRU over rendered plots. No TTL - see module docstring."""

    def __init__(self, max_size: int) -> None:
        self._max_size = max_size
        self._store: OrderedDict[str, RenderResult] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> RenderResult | None:
        with self._lock:
            if key not in self._store:
                return None
            self._store.move_to_end(key)
            return self._store[key]

    def set(self, key: str, value: RenderResult) -> None:
        with self._lock:
            self._store[key] = value
            self._store.move_to_end(key)
            if len(self._store) > self._max_size:
                self._store.popitem(last=False)


@lru_cache(maxsize=1)
def _get_plot_lru() -> _PlotLru:
    """The process's plot LRU, built on first use like `cache.get_cache_service`."""
    return _PlotLru(max_size=_MAX_ENTRIES)


def cached_render(
    record_path: Path,
    version: str,
    kind: str,
    normalized_params: Mapping[str, Any],
    compute: Callable[[], RenderResult],
) -> RenderResult:
    """`compute()`'s result, cached by record/kind/params.

    Checks the in-process LRU first, then the shared Redis cache (a no-op in
    local mode), and only calls `compute` - which may open the record - on a
    miss in both. A Redis hit warms the LRU. Callers must validate `params`
    and normalize them into `normalized_params` before calling this, so a bad
    param 422s before any cache lookup happens.
    """
    key = cache_key(record_path, version, kind, normalized_params)
    lru = _get_plot_lru()

    hit = lru.get(key)
    if hit is not None:
        return hit

    cached = get_cache_service().get(key)
    if cached is not None:
        result = cast("RenderResult", cached)
        lru.set(key, result)
        return result

    result = compute()
    lru.set(key, result)
    get_cache_service().set(key, result, ttl=settings.plot_cache_ttl)
    return result
