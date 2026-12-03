"""Admin user management through HTTP, on top of the refusal tests.

test_admin_authorization.py pins down what unauthorized callers get; this file
covers what an admin can actually do, and the self-protection rules that keep
an admin from locking themselves out.
"""

import uuid

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.api.routes.auth import router as auth_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import User, UserRole, UserStatus
from pypsa_app.backend.settings import current
from tests.support.settings import settings_override
from tests.support.users import add_user, admin_user, authenticate_as

GOOD_PASSWORD = "correct-horse"


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((admin_router, "/admin"),)


@pytest.fixture
def auth_app(app: FastAPI, fake_session_store) -> FastAPI:
    """Admin router plus the real auth router, so password changes can be
    proven by an actual login rather than by peeking at the stored hash.
    """
    app.include_router(auth_router, prefix="/auth")
    return app


def test_list_users_shape(app: FastAPI, db: Session) -> None:
    target = add_user(db)

    res = TestClient(app).get("/admin/users")

    assert res.status_code == 200
    body = res.json()
    assert {u["username"] for u in body["data"]} == {"system", target.username}
    assert body["meta"]["total"] == 2


def test_list_users_filters_by_role(app: FastAPI, db: Session) -> None:
    add_user(db, role=UserRole.ADMIN)

    res = TestClient(app).get(
        "/admin/users",
        params={"filter_q": '{"type": "in", "field": "role", "values": ["admin"]}'},
    )

    assert res.status_code == 200
    assert {u["role"] for u in res.json()["data"]} == {"admin"}


def test_list_users_filters_by_status(app: FastAPI, db: Session) -> None:
    add_user(db, status=UserStatus.PENDING)

    res = TestClient(app).get(
        "/admin/users",
        params={"filter_q": '{"type": "in", "field": "status", "values": ["pending"]}'},
    )

    assert res.status_code == 200
    assert [u["status"] for u in res.json()["data"]] == ["pending"]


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
    # A second admin exists, so demoting yourself is a self-demotion (422),
    # not the last-admin case (409).
    add_user(db, role=UserRole.ADMIN)
    with new_session() as session:
        me = admin_user(session)
        my_id = me.id

    res = TestClient(app).patch(f"/admin/users/{my_id}/role", json={"role": "member"})

    assert res.status_code == 422
    with new_session() as session:
        assert session.get(User, my_id).role == UserRole.ADMIN


def test_admin_approves_a_pending_user(app: FastAPI, db: Session) -> None:
    target = add_user(db, status=UserStatus.PENDING)

    res = TestClient(app).post(f"/admin/users/{target.id}/approve")

    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "active"
    assert body["role"] == "member"


def test_approving_a_non_pending_user_is_422(app: FastAPI, db: Session) -> None:
    target = add_user(db)

    res = TestClient(app).post(f"/admin/users/{target.id}/approve")

    assert res.status_code == 422


def test_admin_deletes_a_user(app: FastAPI, db: Session) -> None:
    target = add_user(db)
    target_id = target.id
    client = TestClient(app)

    res = client.delete(f"/admin/users/{target_id}")

    assert res.status_code == 200
    assert res.json()["message"] == f"User {target.username} deleted successfully"
    with new_session() as session:
        assert session.get(User, target_id) is None
    assert client.get(f"/admin/users/{target_id}").status_code == 404


def test_admin_cannot_delete_themselves(app: FastAPI, db: Session) -> None:
    with new_session() as session:
        my_id = admin_user(session).id

    res = TestClient(app).delete(f"/admin/users/{my_id}")

    assert res.status_code == 422


def test_creating_a_bot_user_is_422(app: FastAPI) -> None:
    """Bot is no longer a role, so it is not even a valid enum value."""
    res = TestClient(app).post(
        "/admin/users",
        json={"username": "ci-bot", "role": "bot", "password": GOOD_PASSWORD},
    )

    assert res.status_code == 422


def test_creating_a_pending_role_user_is_422(app: FastAPI) -> None:
    """Pending is a status now, not a role, so it is not a valid enum value."""
    res = TestClient(app).post(
        "/admin/users",
        json={"username": "waiter", "role": "pending", "password": GOOD_PASSWORD},
    )

    assert res.status_code == 422


def test_admin_creates_a_regular_user_active_by_default(app: FastAPI) -> None:
    res = TestClient(app).post(
        "/admin/users",
        json={"username": "human", "role": "member", "password": GOOD_PASSWORD},
    )

    assert res.status_code == 201
    body = res.json()
    assert body["role"] == "member"
    assert body["status"] == "active"


def test_create_defaults_to_member_role(app: FastAPI) -> None:
    res = TestClient(app).post(
        "/admin/users",
        json={"username": "no-role", "password": GOOD_PASSWORD},
    )

    assert res.status_code == 201
    assert res.json()["role"] == "member"


def test_create_admin_user(app: FastAPI) -> None:
    res = TestClient(app).post(
        "/admin/users",
        json={"username": "boss", "role": "admin", "password": GOOD_PASSWORD},
    )

    assert res.status_code == 201
    assert res.json()["role"] == "admin"


def test_create_requires_a_password(app: FastAPI) -> None:
    res = TestClient(app).post(
        "/admin/users", json={"username": "no-pw", "role": "member"}
    )

    assert res.status_code == 422


def test_create_password_below_min_is_422(app: FastAPI) -> None:
    res = TestClient(app).post(
        "/admin/users",
        json={"username": "shorty", "role": "member", "password": "short"},
    )

    assert res.status_code == 422


def test_duplicate_username_is_409(app: FastAPI, db: Session) -> None:
    existing = add_user(db)

    res = TestClient(app).post(
        "/admin/users",
        json={
            "username": existing.username,
            "role": "member",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 409


def test_duplicate_email_is_409(app: FastAPI) -> None:
    client = TestClient(app)
    client.post(
        "/admin/users",
        json={
            "username": "first",
            "email": "dup@example.com",
            "role": "member",
            "password": GOOD_PASSWORD,
        },
    )

    res = client.post(
        "/admin/users",
        json={
            "username": "second",
            "email": "dup@example.com",
            "role": "member",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 409


# --- password + activation flows, proven through a real login ---------------


def _create(client: TestClient, username: str, **extra: object) -> str:
    body = {
        "username": username,
        "email": f"{username}@example.com",
        "role": "member",
        "password": GOOD_PASSWORD,
    }
    body.update(extra)
    res = client.post("/admin/users", json=body)
    assert res.status_code == 201, res.text
    return res.json()["id"]


class TestLoginFlows:
    """Server mode, so the auth router's login is real."""

    @pytest.fixture
    def settings_overrides(self) -> dict[str, object]:
        return {"mode": "server", "base_url": "http://localhost"}

    def test_created_user_can_log_in(self, auth_app: FastAPI) -> None:
        client = TestClient(auth_app)
        _create(client, "alice")

        by_name = client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        by_email = client.post(
            "/auth/login",
            json={"identifier": "alice@example.com", "password": GOOD_PASSWORD},
        )

        assert by_name.status_code == 200
        assert by_email.status_code == 200

    def test_reset_password_changes_the_login(self, auth_app: FastAPI) -> None:
        client = TestClient(auth_app)
        user_id = _create(client, "alice")
        new_password = "brand-new-secret"

        reset = client.post(
            f"/admin/users/{user_id}/reset-password", json={"password": new_password}
        )
        assert reset.status_code == 204

        old = client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        new = client.post(
            "/auth/login", json={"identifier": "alice", "password": new_password}
        )

        assert old.status_code == 401
        assert new.status_code == 200

    def test_reset_password_revokes_the_targets_sessions(
        self, auth_app: FastAPI, fake_session_store
    ) -> None:
        """An admin reset logs the old password's holder out of every session."""
        client = TestClient(auth_app)
        user_id = _create(client, "alice")
        victim_session = fake_session_store.create_session(uuid.UUID(user_id))
        assert fake_session_store.get_user_id(victim_session) is not None

        reset = client.post(
            f"/admin/users/{user_id}/reset-password",
            json={"password": "brand-new-secret"},
        )
        assert reset.status_code == 204

        assert fake_session_store.get_user_id(victim_session) is None

    def test_reset_password_below_min_is_422(self, auth_app: FastAPI) -> None:
        client = TestClient(auth_app)
        user_id = _create(client, "alice")

        res = client.post(
            f"/admin/users/{user_id}/reset-password", json={"password": "short"}
        )

        assert res.status_code == 422

    def test_disable_blocks_login_and_sets_disabled(self, auth_app: FastAPI) -> None:
        client = TestClient(auth_app)
        user_id = _create(client, "alice")

        disable = client.post(f"/admin/users/{user_id}/disable")
        assert disable.status_code == 200
        assert disable.json()["status"] == "disabled"

        login = client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        assert login.status_code == 403
        assert login.json()["code"] == "account_disabled"

        assert client.get(f"/admin/users/{user_id}").json()["status"] == "disabled"

    def test_enable_flips_a_disabled_user_back_to_active(
        self, auth_app: FastAPI
    ) -> None:
        client = TestClient(auth_app)
        user_id = _create(client, "alice")
        client.post(f"/admin/users/{user_id}/disable")

        blocked = client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        assert blocked.status_code == 403

        enable = client.post(f"/admin/users/{user_id}/enable")
        assert enable.status_code == 200
        assert enable.json()["status"] == "active"

        allowed = client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        assert allowed.status_code == 200

    def test_enabling_an_already_active_user_is_422(self, auth_app: FastAPI) -> None:
        client = TestClient(auth_app)
        user_id = _create(client, "alice")

        res = client.post(f"/admin/users/{user_id}/enable")

        assert res.status_code == 422


def test_disable_refuses_to_disable_self(app: FastAPI, db: Session) -> None:
    add_user(
        db, role=UserRole.ADMIN
    )  # a spare, so this hits self-refusal, not last-admin
    with new_session() as session:
        my_id = admin_user(session).id

    res = TestClient(app).post(f"/admin/users/{my_id}/disable")

    assert res.status_code == 422


# --- last-admin protection --------------------------------------------------


def test_demoting_the_sole_admin_is_409(app: FastAPI, db: Session) -> None:
    with new_session() as session:
        sole_admin_id = admin_user(session).id

    res = TestClient(app).patch(
        f"/admin/users/{sole_admin_id}/role", json={"role": "member"}
    )

    assert res.status_code == 409
    with new_session() as session:
        assert session.get(User, sole_admin_id).role == UserRole.ADMIN


def test_demoting_an_admin_with_a_spare_succeeds(app: FastAPI, db: Session) -> None:
    other_admin = add_user(db, role=UserRole.ADMIN)

    res = TestClient(app).patch(
        f"/admin/users/{other_admin.id}/role", json={"role": "member"}
    )

    assert res.status_code == 200
    assert res.json()["role"] == "member"


def test_disabling_the_sole_admin_is_409(app: FastAPI, db: Session) -> None:
    with new_session() as session:
        sole_admin_id = admin_user(session).id

    res = TestClient(app).post(f"/admin/users/{sole_admin_id}/disable")

    assert res.status_code == 409
    with new_session() as session:
        assert session.get(User, sole_admin_id).status == UserStatus.ACTIVE


def test_disabling_an_admin_with_a_spare_succeeds(
    app: FastAPI, db: Session, fake_session_store
) -> None:
    other_admin = add_user(db, role=UserRole.ADMIN)

    res = TestClient(app).post(f"/admin/users/{other_admin.id}/disable")

    assert res.status_code == 200
    db.refresh(other_admin)
    assert other_admin.status == UserStatus.DISABLED


def test_user_stats_route_is_gone(app: FastAPI, db: Session) -> None:
    """The per-user stats endpoint went with ``Network.user_id``/``Run.user_id``."""
    target = add_user(db)

    res = TestClient(app).get(f"/admin/users/{target.id}/stats")

    assert res.status_code == 404


def test_admin_permissions_route_is_gone(app: FastAPI) -> None:
    assert TestClient(app).get("/admin/permissions").status_code == 404


def test_user_list_carries_no_permissions_key(app: FastAPI) -> None:
    body = TestClient(app).get("/admin/users").json()

    assert body["data"]
    assert all("permissions" not in user for user in body["data"])


def test_reading_a_wallet_creates_it_with_the_default_credit(
    app: FastAPI, db: Session
) -> None:
    settings_override(mode="server", billing_default_monthly_credit=5)
    target = add_user(db)

    res = TestClient(app).get(f"/admin/users/{target.id}/wallet")

    assert res.status_code == 200
    assert res.json() == {
        "user_id": str(target.id),
        "holder_kind": "user",
        "balance": 5_000_000,
        "monthly_credit": 5_000_000,
        "hard_limit": True,
        "currency": current().billing_currency,
    }


def test_patching_a_wallet_sets_and_clears_credit_and_flips_the_limit(
    app: FastAPI, db: Session
) -> None:
    settings_override(mode="server", billing_default_monthly_credit=None)
    target = add_user(db)
    client = TestClient(app)
    url = f"/admin/users/{target.id}/wallet"

    set_ = client.patch(url, json={"monthly_credit": 2_000_000, "hard_limit": False})
    untouched = client.patch(url, json={"hard_limit": True})
    cleared = client.patch(url, json={"monthly_credit": None})

    assert (set_.json()["monthly_credit"], set_.json()["hard_limit"]) == (
        2_000_000,
        False,
    )
    assert untouched.json()["monthly_credit"] == 2_000_000
    assert untouched.json()["hard_limit"] is True
    assert cleared.json()["monthly_credit"] is None
    assert cleared.json()["hard_limit"] is True


def test_a_grant_raises_the_balance(app: FastAPI, db: Session) -> None:
    settings_override(mode="server", billing_default_monthly_credit=None)
    target = add_user(db)

    res = TestClient(app).post(
        f"/admin/users/{target.id}/wallet/grants",
        json={"amount": 3_000_000, "note": "welcome"},
    )

    assert res.status_code == 200
    assert res.json()["balance"] == 3_000_000


def test_a_grant_must_be_positive(app: FastAPI, db: Session) -> None:
    target = add_user(db)

    res = TestClient(app).post(
        f"/admin/users/{target.id}/wallet/grants", json={"amount": 0}
    )

    assert res.status_code == 422
