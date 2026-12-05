"""Admin routes reject before they look anything up.

Two defects motivate this. Handlers in admin/backends.py declared no admin
gate at all and were protected only by a check buried in get_backend. And in
admin/users.py the resource lookup resolved first, so an unauthenticated caller
got 404 for an id that does not exist and 401 for one that does — a way to test
whether a user id is real without being allowed to read it.
"""

import uuid

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    User,
    UserRole,
    UserStatus,
)
from tests.support.users import anonymous, authenticate_as


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((admin_router, "/admin"),)


@pytest.fixture
def real_user_id(app: FastAPI) -> uuid.UUID:
    with new_session() as db:
        user = User(username="target", role=UserRole.MEMBER, status=UserStatus.ACTIVE)
        db.add(user)
        db.commit()
        return user.id


def as_plain_user(app: FastAPI) -> None:
    with new_session() as db:
        user = User(
            username=f"plain-{uuid.uuid4().hex[:6]}",
            role=UserRole.MEMBER,
            status=UserStatus.ACTIVE,
        )
        db.add(user)
        db.commit()
        db.refresh(user)

    authenticate_as(app, user)


BACKEND_ROUTES = [
    ("GET", "/admin/backends"),
    ("GET", "/admin/backends/{bid}"),
    ("PUT", "/admin/backends/{bid}/allowlist"),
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
    """The whole point of resolving the admin gate before the lookup."""
    anonymous(app)
    client = TestClient(app)

    existing = client.get(f"/admin/users/{real_user_id}")
    invented = client.get(f"/admin/users/{uuid.uuid4()}")

    assert existing.status_code == invented.status_code == 401


def test_admin_user_is_403_for_a_member_on_a_real_and_an_invented_id(
    app: FastAPI, real_user_id: uuid.UUID
) -> None:
    as_plain_user(app)
    client = TestClient(app)

    existing = client.get(f"/admin/users/{real_user_id}")
    invented = client.get(f"/admin/users/{uuid.uuid4()}")

    assert existing.status_code == invented.status_code == 403


def test_admin_backend_is_403_for_a_member_on_a_real_and_an_invented_id(
    app: FastAPI,
) -> None:
    with new_session() as db:
        backend = ComputeBackendRow(name="probe", type=BackendType.LOCAL)
        db.add(backend)
        db.commit()
        real_id = backend.id
    as_plain_user(app)
    client = TestClient(app)

    existing = client.get(f"/admin/backends/{real_id}")
    invented = client.get(f"/admin/backends/{uuid.uuid4()}")

    assert existing.status_code == invented.status_code == 403


def test_an_admin_gets_404_for_an_invented_user_or_backend_id(app: FastAPI) -> None:
    with new_session() as db:
        admin = User(
            username="the-admin", role=UserRole.ADMIN, status=UserStatus.ACTIVE
        )
        db.add(admin)
        db.commit()
        db.refresh(admin)
    authenticate_as(app, admin)
    client = TestClient(app)

    assert client.get(f"/admin/users/{uuid.uuid4()}").status_code == 404
    assert client.get(f"/admin/backends/{uuid.uuid4()}").status_code == 404


@pytest.mark.parametrize(
    ("method", "suffix", "body"),
    [
        ("GET", "wallet", None),
        ("PATCH", "wallet", {"hard_limit": False}),
        ("POST", "wallet/grants", {"amount": 1}),
    ],
)
def test_wallet_routes_are_403_for_a_member(
    method: str, suffix: str, body: dict | None, app: FastAPI, real_user_id: uuid.UUID
) -> None:
    as_plain_user(app)

    res = TestClient(app).request(
        method, f"/admin/users/{real_user_id}/{suffix}", json=body
    )

    assert res.status_code == 403


def test_admin_usage_is_403_for_a_member(app: FastAPI) -> None:
    as_plain_user(app)

    assert TestClient(app).get("/admin/usage").status_code == 403
