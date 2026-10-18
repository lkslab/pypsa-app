"""Redis cache infrastructure, decorator, and in-process network cache"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import threading
import time
from collections import OrderedDict
from functools import lru_cache, wraps
from typing import TYPE_CHECKING, Any, TypedDict, cast

from pypsa_app.backend.observability.health import Check, healthy, unhealthy
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import pypsa

try:
    import redis

    REDIS_AVAILABLE = True
except ImportError:
    REDIS_AVAILABLE = False

logger = logging.getLogger(__name__)


class RedisKeyStats(TypedDict):
    """Key counts by namespace plus memory use, for the admin cache view."""

    total_keys: int
    keys_by_type: dict[str, int]
    memory_used: str | None


class NetworkCacheStats(TypedDict):
    """Network cache counters and the entries currently held."""

    size: int
    max_size: int
    ttl_seconds: int
    hits: int
    misses: int
    hit_rate_percent: float
    cached_networks: list[dict[str, str]]


def cache[**P, R](
    namespace: str, ttl: int
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Cache a function's result in Redis, keyed on all of its arguments.

    Args:
        namespace: Key prefix, so entries are groupable and countable by kind.
        ttl: Time to live in seconds.

    """

    def decorator(func: Callable[P, R]) -> Callable[P, R]:
        param_names = list(inspect.signature(func).parameters.keys())

        @wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            values = dict(zip(param_names, args, strict=False))
            values.update(kwargs)

            # Every argument is part of the identity, so the key is a hash of all
            # of them rather than a template of the interesting ones.
            serializable = {}
            for key, value in values.items():
                if hasattr(value, "model_dump"):
                    serializable[key] = value.model_dump()
                else:
                    serializable[key] = value

            cache_hash = hashlib.md5(  # noqa: S324
                json.dumps(serializable, sort_keys=True).encode()
            ).hexdigest()[:12]
            cache_key = f"{namespace}:{cache_hash}"

            cached_data = get_cache_service().get(cache_key)
            if cached_data:
                logger.debug("Cache hit", extra={"cache_key": cache_key})
                return cast("R", cached_data)

            logger.debug("Cache miss", extra={"cache_key": cache_key})
            result = func(*args, **kwargs)
            get_cache_service().set(cache_key, result, ttl=ttl)

            return result

        return wrapper

    return decorator


class CacheService:
    """Generic Redis cache service"""

    def __init__(self) -> None:
        """Initialize Redis connection"""
        # redis-py types sync client methods as Awaitable | Any. Annotate as Any
        # so call sites here don't each have to unwrap it.
        self.redis_client: Any = redis.Redis.from_url(
            cast("str", settings.redis_url), decode_responses=True
        )
        logger.info("Connected to Redis at %s", settings.redis_url)

    def get(self, key: str) -> Any:
        """The cached JSON for a key, or None when there is nothing stored.

        A Redis outage reads as a miss. redis.from_url only builds a lazy pool,
        so the constructor cannot tell whether the server is reachable and the
        fallback to DummyCacheService never fires for a server that went away
        later. Without this, a blip would 500 every cached endpoint.
        """
        try:
            cached_data = self.redis_client.get(key)
        except Exception:
            logger.warning(
                "Cache read failed for %s, treating as a miss", key, exc_info=True
            )
            return None
        if cached_data:
            return json.loads(cached_data)
        return None

    def set(self, key: str, value: Any, ttl: int) -> bool:
        """Store JSON-serializable data under a key for ttl seconds.

        False when the write did not happen, for the same reason as ``get``.
        """
        serialized = json.dumps(value)
        size_mb = len(serialized) / (1024 * 1024)
        try:
            self.redis_client.setex(key, ttl, serialized)
        except Exception:
            logger.warning(
                "Cache write failed for %s, continuing uncached", key, exc_info=True
            )
            return False
        logger.info(
            "Cached data (%.2f MB)",
            size_mb,
            extra={"cache_key": key, "ttl": ttl},
        )
        return True

    def _clear_by_pattern(self, pattern: str) -> int:
        """Delete all keys matching a pattern and return the count."""
        deleted = 0
        for key in self.redis_client.scan_iter(match=pattern):
            self.redis_client.delete(key)
            deleted += 1
        if deleted > 0:
            logger.info("Cleared %d cache entries matching '%s'", deleted, pattern)
        return deleted

    def clear_all_cache(self) -> int:
        """Clear all cached data"""
        return self._clear_by_pattern("*")

    def stats(self) -> RedisKeyStats:
        """Key counts by namespace plus memory use, for the admin cache view."""
        keys_by_type: dict[str, int] = {}
        total = 0
        # scan_iter rather than KEYS, which blocks the server.
        for key in self.redis_client.scan_iter(match="*"):
            total += 1
            namespace = key.split(":")[0]
            keys_by_type[namespace] = keys_by_type.get(namespace, 0) + 1
        info = self.redis_client.info("memory")
        return {
            "total_keys": total,
            "keys_by_type": keys_by_type,
            "memory_used": info.get("used_memory_human"),
        }

    def ping(self) -> bool:
        """Whether Redis is reachable. Answers False rather than raising.

        Callers use this to decide whether to degrade; one that raised would
        force every one of them to wrap it.
        """
        try:
            return bool(self.redis_client.ping())
        except Exception:
            logger.debug("Redis ping failed", exc_info=True)
            return False


class DummyCacheService:
    """No-op cache used in local mode and when Redis is unavailable."""

    def get(self, key: str) -> Any:  # noqa: ARG002 matches CacheService interface
        return None

    def set(self, key: str, value: Any, ttl: int) -> bool:  # noqa: ARG002 matches CacheService interface
        return False

    def clear_all_cache(self) -> int:
        return 0

    def stats(self) -> RedisKeyStats:
        return {"total_keys": 0, "keys_by_type": {}, "memory_used": None}

    def ping(self) -> bool:
        return False


@lru_cache(maxsize=1)
def get_cache_service() -> CacheService | DummyCacheService:
    """The process's cache, connected on first use.

    Local mode never caches. Server mode uses Redis and degrades to a no-op
    cache when Redis is missing or unreachable. Deferred rather than built at
    import, so a caller can settle the configuration first.
    """
    if not settings.redis_enabled:
        return DummyCacheService()
    if not REDIS_AVAILABLE:
        logger.warning("Redis not available - using dummy cache")
        return DummyCacheService()
    try:
        return CacheService()
    except Exception:
        logger.exception(
            "Failed to initialize Redis cache at %s, falling back to no cache",
            settings.redis_url,
        )
        return DummyCacheService()


class NetworkCache:
    """Thread-safe LRU cache for loaded PyPSA networks with TTL"""

    def __init__(self, ttl_seconds: int = 3600, max_size: int = 10) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_size = max_size
        self.cache: OrderedDict[str, tuple[pypsa.Network, float]] = OrderedDict()
        self.hits = self.misses = 0
        self._lock = threading.Lock()

    def get(self, record_path: Path) -> pypsa.Network | None:
        """Get network from cache if not expired (thread-safe)"""
        key = str(record_path)

        with self._lock:
            if key not in self.cache:
                self.misses += 1
                return None

            network, timestamp = self.cache[key]
            if time.time() - timestamp > self.ttl_seconds:
                del self.cache[key]
                self.misses += 1
                return None

            self.cache.move_to_end(key)
            self.hits += 1
            return network

    def set(self, record_path: Path, network: pypsa.Network) -> None:
        """Add network to cache with LRU eviction (thread-safe)"""
        key = str(record_path)

        with self._lock:
            # Evict oldest if at capacity
            if len(self.cache) >= self.max_size and key not in self.cache:
                oldest = next(iter(self.cache))
                del self.cache[oldest]
                logger.debug(
                    "Evicted oldest network from cache (LRU)",
                    extra={
                        "evicted_network": oldest,
                        "cache_size": len(self.cache),
                        "max_size": self.max_size,
                    },
                )

            self.cache[key] = (network, time.time())
            self.cache.move_to_end(key)
            logger.debug(
                "Cached network",
                extra={
                    "record_path": str(record_path),
                    "cache_size": len(self.cache),
                },
            )

    def clear(self) -> None:
        """Clear all cached networks (thread-safe)"""
        with self._lock:
            cached_count = len(self.cache)
            self.cache.clear()
            self.hits = self.misses = 0
            logger.info("Network cache cleared, %d entries dropped", cached_count)

    def stats(self) -> NetworkCacheStats:
        """Get cache statistics (thread-safe)"""
        with self._lock:
            total = self.hits + self.misses
            return {
                "size": len(self.cache),
                "max_size": self.max_size,
                "ttl_seconds": self.ttl_seconds,
                "hits": self.hits,
                "misses": self.misses,
                "hit_rate_percent": round((self.hits / total * 100) if total else 0, 2),
                "cached_networks": [
                    {"record_path": k, "cached_at": time.ctime(t)}
                    for k, (_, t) in self.cache.items()
                ],
            }


@lru_cache(maxsize=1)
def get_network_cache() -> NetworkCache:
    """The process's network cache, built on first use rather than at import.

    Deferred so importing this module does not snapshot the TTL from whatever
    settings said at import time.
    """
    return NetworkCache(ttl_seconds=settings.network_cache_ttl)


class CacheProbe:
    name = "cache"

    async def check(self) -> Check:
        if not settings.redis_enabled:
            return healthy("memory")
        alive = await asyncio.to_thread(get_cache_service().ping)
        return healthy("redis") if alive else unhealthy("redis")
