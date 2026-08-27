"""Service accounts through the admin API and real Bearer authentication.

Built on a real-auth app (no identity override), so the admin acts through a
session cookie and the issued token authenticates through the actual Bearer
path. That is what lets the last_used_at persistence guard be an honest
end-to-end assertion rather than a flush check.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

import pypsa_app.backend.auth.authenticate as authenticate_module
import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.alembic import run_migrations
from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.api.routes.auth import router as auth_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import ApiKey, SnakedispatchBackend, User, UserRole
from pypsa_app.backend.ratelimit import get_limiter
from pypsa_app.backend.settings import SESSION_COOKIE_NAME


@dataclass
class Harness:
    """A real-auth app with an admin client and an anonymous one.

    The admin client carries the session cookie on the instance; the anonymous
    client carries none, so a Bearer token is never shadowed by a cookie.
    """

    admin: TestClient
    anon: TestClient


@pytest.fixture
def harness(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
) -> Harness:
    url = f"sqlite:///{tmp_path}/test.db"
    monkeypatch.setattr(settings_module.settings, "database_url", url)
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(settings_module.settings, "mode", "server")
    run_migrations()
    monkeypatch.setattr(get_limiter(), "enabled", False)
    monkeypatch.setattr(authenticate_module, "get_auth_disabled_user", lambda: None)

    with new_session() as db:
        admin = User(username="admin", role=UserRole.ADMIN)
        db.add(admin)
        db.commit()
        admin_id = admin.id

    session_id = fake_session_store.create_session(admin_id)

    app = FastAPI()
    app.include_router(admin_router, prefix="/admin")
    app.include_router(auth_router, prefix="/auth")
    return Harness(
        admin=TestClient(app, cookies={SESSION_COOKIE_NAME: session_id}),
        anon=TestClient(app),
    )


def _add_backend(name: str) -> UUID:
    with new_session() as db:
        backend = SnakedispatchBackend(name=name, url=f"http://{name}:8000")
        db.add(backend)
        db.commit()
        return backend.id


def _create(admin: TestClient, name: str, **body: object) -> httpx.Response:
    return admin.post("/admin/service-accounts", json={"name": name, **body})


def test_create_returns_the_token_once(harness: Harness) -> None:
    res = _create(harness.admin, "ci-bot")

    assert res.status_code == 201, res.text
    body = res.json()
    assert body["name"] == "ci-bot"
    assert body["token"]
    assert body["key_prefix"] == body["token"][:8]
    assert UUID(body["id"])


def test_list_never_returns_the_token(harness: Harness) -> None:
    created = _create(harness.admin, "ci-bot").json()

    res = harness.admin.get("/admin/service-accounts")

    assert res.status_code == 200
    accounts = res.json()
    assert len(accounts) == 1
    account = accounts[0]
    assert "token" not in account
    assert account["id"] == created["id"]
    assert account["name"] == "ci-bot"
    assert account["key_prefix"] == created["key_prefix"]
    assert account["last_used_at"] is None


def test_token_authenticates_as_the_bot_user(harness: Harness) -> None:
    created = _create(harness.admin, "ci-bot").json()

    res = harness.anon.get(
        "/auth/me", headers={"Authorization": f"Bearer {created['token']}"}
    )

    assert res.status_code == 200, res.text
    me = res.json()
    assert me["id"] == created["id"]
    assert me["username"] == "ci-bot"
    assert me["role"] == "bot"


def test_expired_token_is_401(harness: Harness) -> None:
    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    created = _create(harness.admin, "ci-bot", expires_at=past).json()

    res = harness.anon.get(
        "/auth/me", headers={"Authorization": f"Bearer {created['token']}"}
    )

    assert res.status_code == 401


def test_backend_assignment_is_honored(harness: Harness) -> None:
    backend_a = _add_backend("cluster-a")
    backend_b = _add_backend("cluster-b")

    created = _create(harness.admin, "ci-bot", backend_ids=[str(backend_a)]).json()

    account = harness.admin.get("/admin/service-accounts").json()[0]
    assert {b["id"] for b in account["backends"]} == {str(backend_a)}

    replace = harness.admin.put(
        f"/admin/service-accounts/{created['id']}/backends",
        json={"backend_ids": [str(backend_b)]},
    )
    assert replace.status_code == 204

    account = harness.admin.get("/admin/service-accounts").json()[0]
    assert {b["id"] for b in account["backends"]} == {str(backend_b)}


def test_create_with_unknown_backend_is_404(harness: Harness) -> None:
    res = _create(harness.admin, "ci-bot", backend_ids=[str(uuid4())])

    assert res.status_code == 404


def test_delete_revokes_access_and_removes_the_user(harness: Harness) -> None:
    created = _create(harness.admin, "ci-bot").json()
    token = created["token"]

    delete = harness.admin.delete(f"/admin/service-accounts/{created['id']}")
    assert delete.status_code == 200

    with new_session() as db:
        assert db.get(User, UUID(created["id"])) is None
        # The key row is gone too, not just orphaned, so it cannot linger as a
        # dangling credential (SQLite does not enforce the DB-level cascade).
        orphaned = db.scalar(
            select(func.count())
            .select_from(ApiKey)
            .where(ApiKey.user_id == UUID(created["id"]))
        )
        assert orphaned == 0

    res = harness.anon.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 401


def test_name_conflict_on_create_is_409(harness: Harness) -> None:
    _create(harness.admin, "ci-bot")

    res = _create(harness.admin, "ci-bot")

    assert res.status_code == 409


def test_last_used_at_persists_after_a_real_request(harness: Harness) -> None:
    """Regression guard for the parked bug: last_used_at was flushed onto a
    session that rolled back, so it never landed in the DB."""
    created = _create(harness.admin, "ci-bot").json()

    before = harness.admin.get("/admin/service-accounts").json()[0]
    assert before["last_used_at"] is None

    authed = harness.anon.get(
        "/auth/me", headers={"Authorization": f"Bearer {created['token']}"}
    )
    assert authed.status_code == 200

    after = harness.admin.get("/admin/service-accounts").json()[0]
    assert after["last_used_at"] is not None
