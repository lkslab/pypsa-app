"""Admin routes for inspecting and clearing the Redis cache.

Redis holds one namespace of cached plot renders, so the clear route empties
all of it rather than a scoped subset.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends

from pypsa_app.backend.api.deps import require_permission
from pypsa_app.backend.cache import get_cache_service
from pypsa_app.backend.models import Permission, User
from pypsa_app.backend.schemas.cache import ClearCacheResponse, RedisStatsResponse

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/redis/stats")
def get_redis_stats(
    user: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],  # noqa: ARG001 auth dependency gates the route
) -> RedisStatsResponse:
    """Get Redis cache statistics"""
    service = get_cache_service()
    available = service.ping()
    if not available:
        return RedisStatsResponse(available=False, total_keys=0, keys_by_type={})
    return RedisStatsResponse.model_validate({"available": True, **service.stats()})


# Redis holds one namespace, cached plot renders keyed by record/kind/params,
# so clearing is all or nothing rather than an endpoint that promises a scope
# it cannot honour.
@router.delete("/redis")
def clear_redis_cache(
    user: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],
) -> ClearCacheResponse:
    """Clear all Redis cache"""
    deleted_count = get_cache_service().clear_all_cache()
    logger.info("Redis cache cleared by %s", user.username)
    return ClearCacheResponse(
        message="Cleared all Redis cache", deleted_keys=deleted_count
    )
