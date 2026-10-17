"""Redis cache inspection and clearing for the admin routes.

Redis holds one namespace of cached plot renders, so clearing empties all of it
rather than a scoped subset.
"""

import logging

from pypsa_app.backend.cache import get_cache_service
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.cache import ClearCacheResponse, RedisStatsResponse

logger = logging.getLogger(__name__)


def redis_stats() -> RedisStatsResponse:
    """Cache statistics, or an unavailable report when Redis does not answer."""
    service = get_cache_service()
    if not service.ping():
        return RedisStatsResponse(available=False, total_keys=0, keys_by_type={})
    return RedisStatsResponse.model_validate({"available": True, **service.stats()})


def clear_redis_cache(actor: User) -> ClearCacheResponse:
    """Empty the whole Redis cache namespace."""
    deleted_count = get_cache_service().clear_all_cache()
    logger.info("Redis cache cleared by %s", actor.username)
    return ClearCacheResponse(
        message="Cleared all Redis cache", deleted_keys=deleted_count
    )
