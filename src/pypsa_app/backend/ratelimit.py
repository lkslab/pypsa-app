"""Per route rate limiting via slowapi.

Keyed by `user:<id>` for authenticated non demo users, otherwise by client IP.
"""

import logging
from dataclasses import dataclass
from functools import lru_cache
from uuid import UUID

from fastapi import Request
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from pypsa_app.backend.settings import settings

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


def rate_limit_key(request: Request) -> str:
    user = getattr(request.state, "user", None)
    if user is not None and user.username != settings.demo_username:
        return f"user:{user.id}"
    return f"ip:{get_client_ip(request)}"


@lru_cache(maxsize=1)
def get_limiter() -> Limiter:
    """The process's limiter, built on first use rather than at import.

    Deferred so importing this module does not freeze the rate-limit settings.
    Without the redis client, slowapi cannot use a redis storage, and it
    resolves the uri eagerly. Falls back to in-memory counters, which is
    per-process but better than failing to import.
    """
    return Limiter(
        key_func=rate_limit_key,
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
    key = rate_limit_key(request)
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
