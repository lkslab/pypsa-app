"""HTTP-seam tests for the admin cache endpoints, Redis and the in-process
network cache.

Same admin-authorization ladder as the other admin routers (401/403), pinned
here rather than re-derived. This module only needs 200 vs. 403/401 on each
route, not the full ladder every route already gets elsewhere.
"""

import uuid
from pathlib import Path

import pypsa
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import pypsa_app.backend.api.routes.admin.cache as cache_routes
from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.cache import get_network_cache
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import User, UserRole, UserStatus


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((admin_router, "/admin"))


@pytest.fixture
def fresh_network_cache():
    """The network cache is a process-wide lru_cache singleton, reset around
    the test so entries and counters from other tests never leak in."""
    get_network_cache.cache_clear()
    yield
    get_network_cache.cache_clear()


def add_user(
    db: Session,
    role: UserRole = UserRole.MEMBER,
    status: UserStatus = UserStatus.ACTIVE,
) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role, status=status)
    db.add(user)
    db.commit()
    return user


def authenticate_as(app: FastAPI, user: User) -> None:
    user_id = user.id

    async def _override() -> User:
        with new_session() as session:
            return session.get(User, user_id)

    app.dependency_overrides[get_current_user_optional] = _override


def anonymous(app: FastAPI) -> None:
    async def _none() -> None:
        return None

    app.dependency_overrides[get_current_user_optional] = _none


# --- DELETE /admin/cache/redis ---------------------------------------------


def test_admin_clears_redis_cache(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _StubCacheService:
        def clear_all_cache(self) -> int:
            return 7

    monkeypatch.setattr(cache_routes, "get_cache_service", lambda: _StubCacheService())

    res = TestClient(app).delete("/admin/cache/redis")

    assert res.status_code == 200
    assert res.json()["deleted_keys"] == 7


def test_clear_redis_cache_anonymous_is_401(app: FastAPI, db: Session) -> None:
    anonymous(app)

    res = TestClient(app).delete("/admin/cache/redis")

    assert res.status_code == 401


def test_clear_redis_cache_by_plain_user_is_403(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).delete("/admin/cache/redis")

    assert res.status_code == 403


# --- DELETE /admin/cache/networks ------------------------------------------


def test_admin_clears_network_cache(
    app: FastAPI,
    db: Session,
    fresh_network_cache,
    sample_network: pypsa.Network,
) -> None:
    get_network_cache().set(Path("/nonexistent/record"), sample_network)
    assert get_network_cache().stats()["size"] == 1

    res = TestClient(app).delete("/admin/cache/networks")

    assert res.status_code == 200
    assert "this worker" in res.json()["message"]
    assert get_network_cache().stats()["size"] == 0


def test_clear_network_cache_by_plain_user_is_403(
    app: FastAPI, db: Session, fresh_network_cache
) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).delete("/admin/cache/networks")

    assert res.status_code == 403
