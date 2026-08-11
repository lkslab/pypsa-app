"""Admin routes reject before they look anything up.

Two defects motivate this. Handlers in admin/backends.py declared no permission
at all and were protected only by a check buried in get_backend. And in
admin/users.py the resource lookup resolved first, so an unauthenticated caller
got 404 for an id that does not exist and 401 for one that does — a way to test
whether a user id is real without being allowed to read it.
"""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import User, UserRole


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((admin_router, "/admin"))


@pytest.fixture
def real_user_id(app: FastAPI) -> uuid.UUID:
    with new_session() as db:
        user = User(username="target", role=UserRole.USER)
        db.add(user)
        db.commit()
        return user.id


def anonymous(app: FastAPI) -> None:
    async def _none() -> None:
        return None

    app.dependency_overrides[get_current_user_optional] = _none


def as_plain_user(app: FastAPI) -> None:
    with new_session() as db:
        user = User(username=f"plain-{uuid.uuid4().hex[:6]}", role=UserRole.USER)
        db.add(user)
        db.commit()
        user_id = user.id

    async def _plain() -> User:
        with new_session() as db:
            return db.get(User, user_id)

    app.dependency_overrides[get_current_user_optional] = _plain


BACKEND_ROUTES = [
    ("GET", "/admin/backends"),
    ("GET", "/admin/backends/{bid}"),
    ("GET", "/admin/backends/{bid}/users"),
    ("POST", "/admin/backends/{bid}/users"),
    ("DELETE", "/admin/backends/{bid}/users/{uid}"),
]


@pytest.mark.parametrize(("method", "path"), BACKEND_ROUTES)
def test_backend_routes_refuse_anonymous_callers(
    method: str, path: str, app: FastAPI, real_user_id: uuid.UUID
) -> None:
    anonymous(app)
    url = path.format(bid=uuid.uuid4(), uid=real_user_id)

    res = TestClient(app).request(method, url, json={"user_id": str(real_user_id)})

    assert res.status_code == 401


@pytest.mark.parametrize(("method", "path"), BACKEND_ROUTES)
def test_backend_routes_refuse_a_signed_in_non_admin(
    method: str, path: str, app: FastAPI, real_user_id: uuid.UUID
) -> None:
    as_plain_user(app)
    url = path.format(bid=uuid.uuid4(), uid=real_user_id)

    res = TestClient(app).request(method, url, json={"user_id": str(real_user_id)})

    assert res.status_code == 403


def test_unauthorized_callers_cannot_tell_real_user_ids_from_invented_ones(
    app: FastAPI, real_user_id: uuid.UUID
) -> None:
    """The whole point of resolving the permission before the lookup."""
    anonymous(app)
    client = TestClient(app)

    existing = client.get(f"/admin/users/{real_user_id}")
    invented = client.get(f"/admin/users/{uuid.uuid4()}")

    assert existing.status_code == invented.status_code == 401
