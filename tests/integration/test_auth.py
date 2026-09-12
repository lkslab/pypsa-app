"""Auth endpoints against the live stack.

Every assertion here is about what the API answers to an HTTP request. Nothing
imports the app or reads its database.

Nothing here cleans up after itself. Every invocation leaves one more
`pending-<hex>` account behind, so a long-lived stack accumulates them until
`make test-stack-down` resets it.
"""

from uuid import uuid4

import httpx
import pytest

from tests.integration.conftest import BOOTSTRAP_USER

# For the throwaway accounts this file creates. Clears the server's 8-character
# floor, and is deliberately not the bootstrap admin's.
_TEST_PASSWORD = "throwaway-account-password"


def _second_admin_credentials() -> dict[str, str]:
    """Credentials for an admin the stack must refuse to create."""
    suffix = uuid4().hex[:8]
    return {
        "username": f"second-admin-{suffix}",
        "email": f"second-admin-{suffix}@example.com",
        "password": _TEST_PASSWORD,
    }


def test_setup_is_closed_once_an_admin_exists(
    api: httpx.Client, anon: httpx.Client
) -> None:
    """The second `POST /auth/setup` is a 409, whoever sends it.

    Depends on `api` for the ordering as much as the client. That fixture is what
    bootstraps the admin, so requesting it first is what makes "once an admin
    exists" true on a cold stack.
    """
    for client in (anon, api):
        response = client.post("/api/v1/auth/setup", json=_second_admin_credentials())
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "Setup has already been completed"


def test_register_creates_a_pending_user_that_cannot_log_in(
    api: httpx.Client, anon: httpx.Client
) -> None:
    """A self-registered account exists but is refused at login until approved.

    Depends on `api` for the ordering, not the client. A registered user carries
    a password hash, and that alone is what closes `/auth/setup`, whatever the
    user's role. Registering first on a cold stack would lock the bootstrap
    admin out for good, so the admin has to exist before this runs.

    Username and email are both unique per run, because `register` 409s on either
    and the stack is not reset between `make test-integration` invocations.
    """
    capabilities = anon.get("/api/v1/version/").json()["auth"]
    assert capabilities["registration_enabled"], (
        "the stack under test must run with AUTH_REGISTRATION_ENABLED=true, "
        "which compose/compose.test.yaml sets"
    )

    suffix = uuid4().hex[:8]
    credentials = {
        "username": f"pending-{suffix}",
        "email": f"pending-{suffix}@example.com",
        "password": _TEST_PASSWORD,
    }

    registered = anon.post("/api/v1/auth/register", json=credentials)
    assert registered.status_code == 201, registered.text
    assert registered.json()["username"] == credentials["username"]
    # Role (instance-wide admin capability) and status (account lifecycle) are
    # split: a fresh self-registration is an ordinary member, just not yet
    # active.
    assert registered.json()["role"] == "member"
    assert registered.json()["status"] == "pending"

    # Correct credentials, but the account still awaits an admin. 403, not 401,
    # because the account is real and the caller proved it owns it.
    login = anon.post(
        "/api/v1/auth/login",
        json={"identifier": credentials["username"], "password": _TEST_PASSWORD},
    )
    assert login.status_code == 403, login.text


def test_approve_then_disable_then_enable_gate_login(
    api: httpx.Client, anon: httpx.Client
) -> None:
    """The admin-side account lifecycle, each step checked at login.

    `approve` moves pending -> active and login starts working; `disable`
    revokes that regardless of role, `.../deactivate` no longer exists; `enable`
    restores it. Chained in one test because each step's login check is the
    only black-box evidence the previous admin action actually landed.
    """
    suffix = uuid4().hex[:8]
    credentials = {
        "username": f"lifecycle-{suffix}",
        "email": f"lifecycle-{suffix}@example.com",
        "password": _TEST_PASSWORD,
    }
    registered = anon.post("/api/v1/auth/register", json=credentials)
    assert registered.status_code == 201, registered.text
    user_id = registered.json()["id"]

    def _login() -> httpx.Response:
        return anon.post(
            "/api/v1/auth/login",
            json={"identifier": credentials["username"], "password": _TEST_PASSWORD},
        )

    assert _login().status_code == 403, "a pending account must not be able to log in"

    approved = api.post(f"/api/v1/admin/users/{user_id}/approve")
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "active"
    assert approved.json()["role"] == "member"

    login = _login()
    assert login.status_code == 200, login.text

    disabled = api.post(f"/api/v1/admin/users/{user_id}/disable")
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["status"] == "disabled"

    disabled_login = _login()
    assert disabled_login.status_code == 403, disabled_login.text

    enabled = api.post(f"/api/v1/admin/users/{user_id}/enable")
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["status"] == "active"

    reenabled_login = _login()
    assert reenabled_login.status_code == 200, reenabled_login.text


def test_login_with_a_wrong_password_is_401(
    api: httpx.Client, anon: httpx.Client
) -> None:
    """An existing account plus a wrong password is refused without a hint."""
    # The identifier below has to name a real account for the test to be about
    # the password at all, so confirm it is the one holding the session.
    assert api.get("/api/v1/auth/me").json()["username"] == BOOTSTRAP_USER["username"]

    response = anon.post(
        "/api/v1/auth/login",
        json={
            "identifier": BOOTSTRAP_USER["username"],
            "password": "not-the-password",
        },
    )
    assert response.status_code == 401, response.text
    assert response.json()["detail"] == "Invalid credentials"


def test_me_returns_the_signed_in_admin(api: httpx.Client) -> None:
    """The session cookie the `api` fixture holds identifies the bootstrap admin."""
    response = api.get("/api/v1/auth/me")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["username"] == BOOTSTRAP_USER["username"]
    assert body["role"] == "admin"
    assert body["status"] == "active"


@pytest.mark.parametrize(
    "path", ["/api/v1/auth/me", "/api/v1/projects/", "/api/v1/runs/"]
)
def test_protected_routes_reject_an_anonymous_caller(
    anon: httpx.Client, path: str
) -> None:
    """No cookie, no data: authentication comes before any permission check."""
    assert anon.get(path).status_code == 401
