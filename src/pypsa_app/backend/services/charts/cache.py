"""The chart render cache: an in-process LRU in front of the Redis layer.

The key holds the engine salt and each record's version, so neither a compiler
change nor a reconverted record ever serves an old render.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.cache import get_cache_service
from pypsa_app.backend.kernel.record import record_state
from pypsa_app.backend.kernel.workdir import NetworkNotFoundError
from pypsa_app.backend.schemas.charts import ChartSpec
from pypsa_app.backend.services.charts.spec import ENGINE_SALT
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

__all__ = ["cache_key", "cached_file_spec", "cached_spec", "file_version"]

_MAX_ENTRIES = 256


def cache_key(
    definition_dump: Mapping[str, Any],
    record_paths: Sequence[Path],
    versions: Sequence[str],
) -> str:
    """A stable key over the engine salt, the definition and the ordered records.

    `definition_dump` carries the query in full, so `{}` and its explicit
    defaults hash alike. Record order matters, `versions` aligns with `record_paths`.
    """
    records = [[str(p), v] for p, v in zip(record_paths, versions, strict=True)]
    payload = [ENGINE_SALT, definition_dump, records]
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
    definition_dump: Mapping[str, Any],
    record_paths: Sequence[Path],
    compute: Callable[[], ChartSpec],
    *,
    keep: Callable[[ChartSpec], bool] | None = None,
) -> ChartSpec:
    """`compute()`'s spec, cached by `cache_key`.

    Checks the LRU, then the shared Redis cache (a no-op in local mode), and
    calls `compute` only on a miss in both. A Redis hit warms the LRU. Reads
    only each record's manifest for its version before the lookup, so a hit
    never opens a record's SQL door; a record gone by then is a 404. A
    computed spec `keep` refuses is returned but not stored.
    """
    try:
        versions = [record_state(p) for p in record_paths]
    except OSError as exc:
        raise NetworkNotFoundError from exc
    return _cached(definition_dump, record_paths, versions, compute, keep=keep)


def file_version(path: Path) -> str:
    """A plain file's version for the key: its size and mtime."""
    stat = path.stat()
    return f"{stat.st_size}:{stat.st_mtime_ns}"


def cached_file_spec(
    definition_dump: Mapping[str, Any],
    files: Sequence[Path],
    compute: Callable[[], ChartSpec],
    *,
    keep: Callable[[ChartSpec], bool] | None = None,
) -> ChartSpec:
    """`cached_spec` for an input source: keyed on the files it reads, by
    `file_version`, instead of on records. A computed spec `keep` refuses is
    returned but not stored: one drawn while a resource was unreachable."""
    return _cached(
        definition_dump, files, [file_version(p) for p in files], compute, keep=keep
    )


def _cached(
    definition_dump: Mapping[str, Any],
    paths: Sequence[Path],
    versions: Sequence[str],
    compute: Callable[[], ChartSpec],
    *,
    keep: Callable[[ChartSpec], bool] | None = None,
) -> ChartSpec:
    key = cache_key(definition_dump, paths, versions)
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
    if keep is not None and not keep(spec):
        return spec
    lru.set(key, spec)
    get_cache_service().set(
        key, spec.model_dump(mode="json"), ttl=settings.chart_cache_ttl
    )
    return spec
