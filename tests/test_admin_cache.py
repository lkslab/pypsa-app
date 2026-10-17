"""HTTP-seam tests for the admin cache endpoints (Redis).

Same admin-authorization ladder as the other admin routers (401/403), pinned
here rather than re-derived. This module only needs 200 vs. 403/401 on each
route, not the full ladder every route already gets elsewhere.
"""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import pypsa_app.backend.services.redis_admin as redis_admin
from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import User, UserRole, UserStatus


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((admin_router, "/admin"))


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


# --- GET /admin/cache/redis/stats ------------------------------------------


def test_redis_stats_unavailable_when_ping_fails(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _DownCacheService:
        def ping(self) -> bool:
            return False

    monkeypatch.setattr(redis_admin, "get_cache_service", lambda: _DownCacheService())
    authenticate_as(app, add_user(db, UserRole.ADMIN))

    res = TestClient(app).get("/admin/cache/redis/stats")

    assert res.status_code == 200
    assert res.json()["available"] is False
    assert res.json()["total_keys"] == 0


# --- DELETE /admin/cache/redis ---------------------------------------------


def test_admin_clears_redis_cache(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _StubCacheService:
        def clear_all_cache(self) -> int:
            return 7

    monkeypatch.setattr(redis_admin, "get_cache_service", lambda: _StubCacheService())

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
