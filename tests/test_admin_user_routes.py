"""Admin user management through HTTP, on top of the refusal tests.

test_admin_authorization.py pins down what unauthorized callers get; this file
covers what an admin can actually do, and the self-protection rules that keep
an admin from locking themselves out.
"""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import User, UserRole


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((admin_router, "/admin"))


def add_user(db: Session, role: UserRole = UserRole.USER) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role)
    db.add(user)
    db.commit()
    return user


def authenticate_as(app: FastAPI, user: User) -> None:
    user_id = user.id

    async def _override() -> User:
        with new_session() as session:
            return session.get(User, user_id)

    app.dependency_overrides[get_current_user_optional] = _override


def test_list_users_shape(app: FastAPI, db: Session) -> None:
    target = add_user(db)

    res = TestClient(app).get("/admin/users")

    assert res.status_code == 200
    body = res.json()
    assert {u["username"] for u in body["data"]} == {"system", target.username}
    assert body["meta"]["total"] == 2


def test_list_users_filters_by_role(app: FastAPI, db: Session) -> None:
    add_user(db, UserRole.PENDING)

    res = TestClient(app).get(
        "/admin/users",
        params={"filter_q": '{"type": "in", "field": "role", "values": ["pending"]}'},
    )

    assert res.status_code == 200
    assert [u["role"] for u in res.json()["data"]] == ["pending"]


def test_get_user_detail(app: FastAPI, db: Session) -> None:
    target = add_user(db)

    res = TestClient(app).get(f"/admin/users/{target.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["id"] == str(target.id)
    assert body["username"] == target.username


def test_unknown_user_is_404_for_an_admin(app: FastAPI) -> None:
    res = TestClient(app).get(f"/admin/users/{uuid.uuid4()}")

    assert res.status_code == 404


def test_plain_user_gets_403_on_the_list(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/admin/users")

    assert res.status_code == 403


def test_admin_promotes_a_user(app: FastAPI, db: Session) -> None:
    target = add_user(db)

    res = TestClient(app).patch(
        f"/admin/users/{target.id}/role", json={"role": "admin"}
    )

    assert res.status_code == 200
    assert res.json()["role"] == "admin"
    db.refresh(target)
    assert target.role == UserRole.ADMIN


def test_admin_cannot_demote_themselves(app: FastAPI, db: Session) -> None:
    with new_session() as session:
        me = session.query(User).filter_by(username="system").one()
        my_id = me.id

    res = TestClient(app).patch(f"/admin/users/{my_id}/role", json={"role": "user"})

    assert res.status_code == 400
    with new_session() as session:
        assert session.get(User, my_id).role == UserRole.ADMIN


def test_admin_approves_a_pending_user(app: FastAPI, db: Session) -> None:
    target = add_user(db, UserRole.PENDING)

    res = TestClient(app).post(f"/admin/users/{target.id}/approve")

    assert res.status_code == 200
    assert res.json()["role"] == "user"


def test_approving_a_non_pending_user_is_400(app: FastAPI, db: Session) -> None:
    target = add_user(db)

    res = TestClient(app).post(f"/admin/users/{target.id}/approve")

    assert res.status_code == 400


def test_admin_deletes_a_user(app: FastAPI, db: Session) -> None:
    target = add_user(db)
    target_id = target.id

    res = TestClient(app).delete(f"/admin/users/{target_id}")

    assert res.status_code == 200
    with new_session() as session:
        assert session.get(User, target_id) is None


def test_admin_cannot_delete_themselves(app: FastAPI, db: Session) -> None:
    with new_session() as session:
        my_id = session.query(User).filter_by(username="system").one().id

    res = TestClient(app).delete(f"/admin/users/{my_id}")

    assert res.status_code == 400


def test_admin_creates_a_bot_user(app: FastAPI) -> None:
    res = TestClient(app).post(
        "/admin/users", json={"username": "ci-bot", "role": "bot"}
    )

    assert res.status_code == 201
    assert res.json()["role"] == "bot"


def test_only_bots_can_be_created_via_api(app: FastAPI) -> None:
    res = TestClient(app).post(
        "/admin/users", json={"username": "human", "role": "user"}
    )

    assert res.status_code == 400


def test_duplicate_username_is_409(app: FastAPI, db: Session) -> None:
    existing = add_user(db)

    res = TestClient(app).post(
        "/admin/users", json={"username": existing.username, "role": "bot"}
    )

    assert res.status_code == 409
