"""The chart render cache: an in-process LRU in front of the Redis layer.

The key holds the engine salt and each record's version, so neither a source
change nor a reconverted record ever serves an old payload.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.cache import get_cache_service
from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.process_state import Holder
from pypsa_app.backend.schemas.charts import ChartPayload
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.record import record_version

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from pypsa_app.backend.services.charts.inputs.resolve import InputFile

__all__ = ["ENGINE_SALT", "cache_key", "cached_file_payload", "cached_payload"]

# Bump whenever a source changes its payload, so old cached renders are not served.
ENGINE_SALT = "7"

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
    """Thread-safe in-process LRU over rendered payloads."""

    def __init__(self, max_size: int) -> None:
        self._max_size = max_size
        self._store: OrderedDict[str, ChartPayload] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> ChartPayload | None:
        with self._lock:
            if key not in self._store:
                return None
            self._store.move_to_end(key)
            return self._store[key]

    def set(self, key: str, value: ChartPayload) -> None:
        with self._lock:
            self._store[key] = value
            self._store.move_to_end(key)
            if len(self._store) > self._max_size:
                self._store.popitem(last=False)


lru: Holder[_Lru] = Holder(lambda: _Lru(max_size=_MAX_ENTRIES))


def _through_cache(key: str, compute: Callable[[], ChartPayload]) -> ChartPayload:
    """`compute()`'s payload under `key`, from the LRU, then Redis, else computed."""
    local = lru.current()

    hit = local.get(key)
    if hit is not None:
        return hit

    cached = get_cache_service().get(key)
    if cached is not None:
        payload = ChartPayload.model_validate(cached)
        local.set(key, payload)
        return payload

    payload = compute()
    local.set(key, payload)
    get_cache_service().set(
        key, payload.model_dump(mode="json"), ttl=settings.chart_cache_ttl
    )
    return payload


def cached_payload(
    definition_dump: Mapping[str, Any],
    record_paths: Sequence[Path],
    compute: Callable[[], ChartPayload],
) -> ChartPayload:
    """`compute()`'s payload, cached by `cache_key`.

    Checks the LRU, then the shared Redis cache, and computes only on a miss in both.
    """
    try:
        versions = [record_version(p) for p in record_paths]
    except OSError as exc:
        msg = "Network not found"
        raise NotFoundError(msg) from exc
    return _through_cache(cache_key(definition_dump, record_paths, versions), compute)


def cached_file_payload(
    definition_dump: Mapping[str, Any],
    files: Sequence[InputFile],
    compute: Callable[[], ChartPayload],
) -> ChartPayload:
    """`compute()`'s payload, keyed on each input file's path and content hash."""
    key = cache_key(
        definition_dump, [Path(f.path) for f in files], [f.sha256 for f in files]
    )
    return _through_cache(key, compute)
