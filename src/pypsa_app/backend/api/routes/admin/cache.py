"""Admin routes for inspecting and clearing the Redis cache."""

from typing import Annotated

from fastapi import APIRouter, Depends

from pypsa_app.backend.api.deps import require_permission
from pypsa_app.backend.models import Permission, User
from pypsa_app.backend.schemas.cache import ClearCacheResponse, RedisStatsResponse
from pypsa_app.backend.services import redis_admin

router = APIRouter()


@router.get("/redis/stats")
def get_redis_stats(
    user: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],  # noqa: ARG001 auth dependency gates the route
) -> RedisStatsResponse:
    """Get Redis cache statistics"""
    return redis_admin.redis_stats()


@router.delete("/redis")
def clear_redis_cache(
    user: Annotated[User, Depends(require_permission(Permission.SYSTEM_MANAGE))],
) -> ClearCacheResponse:
    """Clear all Redis cache"""
    return redis_admin.clear_redis_cache(user)
