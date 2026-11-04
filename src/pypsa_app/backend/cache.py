"""Redis cache infrastructure"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, TypedDict, cast

import redis

from pypsa_app.backend.observability.health import Check, healthy, unhealthy
from pypsa_app.backend.process_state import Holder
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)


class RedisKeyStats(TypedDict):
    """Key counts by namespace plus memory use, for the admin cache view."""

    total_keys: int
    keys_by_type: dict[str, int]
    memory_used: str | None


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
        so the constructor cannot tell whether the server is reachable. Without
        this, a blip would 500 every cached endpoint.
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
    """No-op cache for local mode."""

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


def _build_cache_service() -> CacheService | DummyCacheService:
    """Local mode never caches; server mode uses Redis."""
    if not settings.redis_enabled:
        return DummyCacheService()
    return CacheService()


service: Holder[CacheService | DummyCacheService] = Holder(_build_cache_service)


def get_cache_service() -> CacheService | DummyCacheService:
    """The process's cache, connected on first use."""
    return service.current()


class CacheProbe:
    name = "cache"

    async def check(self) -> Check:
        if not settings.redis_enabled:
            return healthy("memory")
        alive = await asyncio.to_thread(get_cache_service().ping)
        return healthy("redis") if alive else unhealthy("redis")
