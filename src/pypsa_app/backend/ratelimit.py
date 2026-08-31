"""Per route rate limiting, dependency-injected on top of the limits library.

Keyed by `user:<id>` for authenticated non demo users, otherwise by client IP.
Counters live in the storage of `app.state.rate_limiter` (Redis in server mode);
an app without that attribute is not rate limited at all. Storage failure is a
503 on the request: fail closed rather than open.
"""

import logging
import time
from dataclasses import dataclass
from math import ceil

from fastapi import Depends, HTTPException, Request
from limits import RateLimitItem, parse_many
from limits.aio.storage import RedisStorage, Storage
from limits.aio.strategies import SlidingWindowCounterRateLimiter
from limits.errors import StorageError

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.models import User
from pypsa_app.backend.settings import Settings, settings

logger = logging.getLogger(__name__)


def get_client_ip(request: Request) -> str:
    if settings.trust_cloudflare_ip:
        cf_ip = request.headers.get("cf-connecting-ip")
        if cf_ip:
            return cf_ip
    if request.client:
        return request.client.host
    return "unknown"


def rate_limit_key(request: Request, user: User | None) -> str:
    if user is not None and user.username != settings.demo_username:
        return f"user:{user.id}"
    return f"ip:{get_client_ip(request)}"


@dataclass(frozen=True)
class RateLimiter:
    """The parsed limit tiers and the storage they are counted in."""

    storage: Storage
    strategy: SlidingWindowCounterRateLimiter
    default: list[RateLimitItem]
    login: list[RateLimitItem]
    expensive: list[RateLimitItem]


def build_rate_limiter(
    settings: Settings, storage: Storage | None = None
) -> RateLimiter:
    """Parse the configured tiers; default to Redis-backed counters."""
    if storage is None:
        storage = RedisStorage(
            f"async+{settings.redis_url}",
            implementation="redispy",
            wrap_exceptions=True,
        )
    return RateLimiter(
        storage=storage,
        strategy=SlidingWindowCounterRateLimiter(storage),
        default=parse_many(settings.ratelimit_default),
        login=parse_many(settings.ratelimit_login),
        expensive=parse_many(settings.ratelimit_expensive),
    )


async def _enforce(request: Request, user: User | None, tier: str) -> None:
    """Count this request against every window of the tier, 429 when one is spent.

    The tier name is an extra counter identifier, so two tiers configured with
    an identical limit string never share a bucket. Storage failure is a 503:
    fail closed, matching the session store's Redis-outage policy.
    """
    limiter: RateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        return
    key = rate_limit_key(request, user)
    items: list[RateLimitItem] = getattr(limiter, tier)
    try:
        for item in items:
            if await limiter.strategy.hit(item, tier, key):
                continue
            stats = await limiter.strategy.get_window_stats(item, tier, key)
            retry_after = max(0, ceil(stats.reset_time - time.time()))
            logger.warning(
                "Rate limit exceeded",
                extra={
                    "key": key,
                    "path": request.url.path,
                    "method": request.method,
                    "limit": str(item),
                },
            )
            raise HTTPException(
                status_code=429,
                detail=f"Too many requests. Try again in {retry_after} seconds.",
                headers={"Retry-After": str(retry_after)},
            )
    except StorageError:
        logger.exception("Rate limit storage error")
        raise HTTPException(
            status_code=503,
            detail="Rate limiting temporarily unavailable. Please try again.",
        ) from None


async def rate_limit_default(
    request: Request, user: User | None = Depends(get_current_user_optional)
) -> None:
    await _enforce(request, user, "default")


async def rate_limit_login(
    request: Request, user: User | None = Depends(get_current_user_optional)
) -> None:
    await _enforce(request, user, "login")


async def rate_limit_expensive(
    request: Request, user: User | None = Depends(get_current_user_optional)
) -> None:
    await _enforce(request, user, "expensive")
