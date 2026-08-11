import logging

from fastapi import APIRouter, Depends

from pypsa_app.backend.api.deps import require_permission
from pypsa_app.backend.cache import get_cache_service, get_network_cache
from pypsa_app.backend.models import Permission, User
from pypsa_app.backend.schemas.cache import (
    ClearCacheResponse,
    NetworkCacheStatsResponse,
    RedisStatsResponse,
)
from pypsa_app.backend.schemas.common import MessageResponse

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/redis/stats", response_model=RedisStatsResponse)
def get_redis_stats(
    user: User = Depends(require_permission(Permission.SYSTEM_MANAGE)),
) -> RedisStatsResponse:
    """Get Redis cache statistics"""
    service = get_cache_service()
    available = service.ping()
    if not available:
        return RedisStatsResponse(available=False, total_keys=0, keys_by_type={})
    return RedisStatsResponse.model_validate({"available": True, **service.stats()})


@router.get("/networks/stats", response_model=NetworkCacheStatsResponse)
def get_network_cache_stats(
    user: User = Depends(require_permission(Permission.SYSTEM_MANAGE)),
) -> NetworkCacheStatsResponse:
    """Get in-memory PyPSA network cache statistics"""
    return NetworkCacheStatsResponse.model_validate(get_network_cache().stats())


# Redis holds one namespace, the @cache-decorated run outputs, and its keys are
# hashes of the call arguments. Nothing can be selected out of it by network or
# by plot, so clearing is all or nothing rather than an endpoint that promises
# a scope it cannot honour.
@router.delete("/redis", response_model=ClearCacheResponse)
def clear_redis_cache(
    user: User = Depends(require_permission(Permission.SYSTEM_MANAGE)),
) -> ClearCacheResponse:
    """Clear all Redis cache"""
    deleted_count = get_cache_service().clear_all_cache()
    logger.info("Redis cache cleared by %s", user.username)
    return ClearCacheResponse(
        message="Cleared all Redis cache", deleted_keys=deleted_count
    )


@router.delete("/networks", response_model=MessageResponse)
def clear_network_cache(
    user: User = Depends(require_permission(Permission.SYSTEM_MANAGE)),
) -> MessageResponse:
    """Clear this worker's in-memory PyPSA network cache."""
    get_network_cache().clear()
    logger.info("Network cache cleared by %s", user.username)
    return MessageResponse(
        message=(
            "PyPSA network cache cleared for this worker. Other workers keep "
            "their copies until the entries expire."
        )
    )
