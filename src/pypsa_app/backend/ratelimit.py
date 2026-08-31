"""Per route rate limiting via slowapi.

Keyed by `user:<id>` for authenticated non demo users, otherwise by client IP.
"""

import logging
import time
from dataclasses import dataclass
from functools import lru_cache
from math import ceil
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from limits import RateLimitItem, parse_many
from limits.aio.storage import RedisStorage, Storage
from limits.aio.strategies import SlidingWindowCounterRateLimiter
from limits.errors import StorageError
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.models import User
from pypsa_app.backend.settings import Settings, settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RateLimitIdentity:
    """The slice of a user the rate-limit key needs.

    Stored on request.state instead of the ORM row, so the limiter never holds
    a detached User bound to a session that has closed.
    """

    id: UUID
    username: str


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


def _state_user_key(request: Request) -> str:
    """slowapi key_func shim; the middleware puts the identity on request.state."""
    return rate_limit_key(request, getattr(request.state, "user", None))


@lru_cache(maxsize=1)
def get_limiter() -> Limiter:
    """The process's limiter, built on first use rather than at import.

    Deferred so importing this module does not freeze the rate-limit settings.
    Without the redis client, slowapi cannot use a redis storage, and it
    resolves the uri eagerly. Falls back to in-memory counters, which is
    per-process but better than failing to import.
    """
    return Limiter(
        key_func=_state_user_key,
        storage_uri=settings.redis_url,
        enabled=settings.ratelimit_active,
        swallow_errors=True,
        headers_enabled=True,
        strategy="moving-window",
        default_limits=[settings.ratelimit_default],
    )


class APIRateLimitMiddleware(SlowAPIMiddleware):
    """Apply slowapi's middleware-level rate limit only to /api/* paths."""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        if not request.url.path.startswith("/api/"):
            return await call_next(request)
        return await super().dispatch(request, call_next)


def rate_limit_exceeded_handler(
    request: Request, exc: RateLimitExceeded
) -> JSONResponse:
    """Return 429 with Retry-After + X-RateLimit-* headers, log the hit."""
    key = rate_limit_key(request, getattr(request.state, "user", None))
    logger.warning(
        "Rate limit exceeded",
        extra={
            "path": request.url.path,
            "method": request.method,
            "key": key,
            "limit": str(exc.detail),
        },
    )
    limit_info = getattr(request.state, "view_rate_limit", None)
    headers: dict[str, str] = {}
    # slowapi only exposes its rate-limit headers by mutating a Response
    if limit_info is not None:
        probe = Response()
        request.app.state.limiter._inject_headers(probe, limit_info)  # noqa: SLF001 slowapi's only header-injection hook
        headers = {
            k: v for k, v in probe.headers.items() if k.lower() != "content-length"
        }

    retry_after = headers.get("retry-after")
    msg = (
        f"Too many requests. Try again in {retry_after} seconds."
        if retry_after
        else "Too many requests. Please slow down."
    )
    return JSONResponse(status_code=429, content={"detail": msg}, headers=headers)
