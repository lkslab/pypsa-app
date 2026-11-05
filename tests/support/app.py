"""Build the real app for each shape of deployment, without serving it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.main import create_app
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from fastapi import FastAPI

# Server mode needs both URLs, but nothing connects until lifespan.
POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://localhost:6379/0"
VERSION_PATH = f"{API_V1_PREFIX}/version/"


def build(**overrides: object) -> FastAPI:
    """An app from the installed settings, rebuilt through the helper only when
    overridden: legacy attribute patches (server-only fields in local mode)
    would not survive a revalidation."""
    return create_app(settings_override(**overrides) if overrides else None)


def build_authenticated(**overrides: object) -> FastAPI:
    """A server-mode app with auth on and the rate limiter off."""
    # Limiter off, or every request over the app would count against Redis.
    return build(
        **{
            "mode": "server",
            "database_url": POSTGRES_URL,
            "redis_url": REDIS_URL,
            "ratelimit_enabled": False,
        }
        | overrides
    )


def paths(app: FastAPI) -> set[str]:
    """The route paths of `app`'s OpenAPI schema."""
    return set(app.openapi()["paths"])
