"""OIDC login against a real IdP (Dex), black-box over HTTP.

Dex's config (tests/integration/fixtures/dex/config.yaml) issues from
`http://dex:5556/dex`, the compose-network hostname the api container
resolves. This suite runs on the host, so only the test's own connections
get rewritten to `localhost:5556`, the port compose.test.yaml publishes. The
app-side issuer stays `http://dex:5556/dex` throughout, matching the api
service's `OIDC_ISSUER_URL`.

The fixture user is `oidc-user@example.com` / `oidc-password`, a fixed
bcrypt hash baked into the Dex config. Runs are re-runnable on a warm stack,
since a prior run may already have JIT-provisioned and approved the user, so
only the final login's outcome is asserted, not whether provisioning just
happened.
"""

import json
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from tests.integration.conftest import REQUEST_TIMEOUT

OIDC_USER_EMAIL = "oidc-user@example.com"
OIDC_USER_PASSWORD = "oidc-password"
OIDC_PROVIDER_NAME = "Dex"

_LOGIN_START = "/api/v1/auth/oidc/login"
_CALLBACK = "/api/v1/auth/oidc/callback"
_STATE_COOKIE = "pypsa_oidc_state"
_SESSION_COOKIE = "pypsa_session"

# Dex's issuer names this inside the compose network, the test reaches it
# through the published port instead.
_DEX_INTERNAL_NETLOC = "dex:5556"
_DEX_HOST_FROM_TEST = "localhost:5556"


def _for_test(url: str) -> str:
    """Rewrite Dex's compose-internal host to the port the test can reach.

    Only the test's own connections are rewritten here, the app-side issuer
    stays `http://dex:5556/dex`, exactly what compose.test.yaml sets.
    """
    parts = urlsplit(url)
    if parts.netloc != _DEX_INTERNAL_NETLOC:
        return url
    return urlunsplit(parts._replace(netloc=_DEX_HOST_FROM_TEST))


def _new_browser(base_url: str) -> httpx.Client:
    """A from-scratch cookie jar, standing in for one browser's OIDC round trip.

    Never follows redirects automatically, every hop in the flow is asserted
    on explicitly, since the flow crosses from the app's own host to Dex's
    and back.
    """
    return httpx.Client(
        base_url=base_url, follow_redirects=False, timeout=REQUEST_TIMEOUT
    )


def _start_login(browser: httpx.Client) -> tuple[str, str]:
    """`GET` the login route without following it. Returns (idp_url, state)."""
    response = browser.get(_LOGIN_START, follow_redirects=False)
    assert response.status_code == 307, response.text
    authorization_url = response.headers["location"]
    state = response.cookies.get(_STATE_COOKIE)
    assert state, f"{_LOGIN_START} did not set a {_STATE_COOKIE!r} cookie"
    return authorization_url, state


def _submit_dex_login(browser: httpx.Client, authorization_url: str) -> httpx.Response:
    """Follow Dex's own redirect chain to its login form and submit it.

    `authorization_endpoint` -> the local-connector redirect -> the login form
    is one `follow_redirects=True` hop, since Dex's own 302s are same-host
    relative redirects. The returned response is Dex's redirect back to the
    app's callback, code and state attached, not followed.
    """
    login_page = browser.get(_for_test(authorization_url), follow_redirects=True)
    assert login_page.status_code == 200, login_page.text
    assert "Log in to Your Account" in login_page.text, login_page.text

    return browser.post(
        str(login_page.url),
        data={"login": OIDC_USER_EMAIL, "password": OIDC_USER_PASSWORD},
        follow_redirects=False,
    )


def _complete_oidc_login(base_url: str) -> httpx.Response:
    """Run the whole code flow through Dex, ending on the app callback's response.

    A fresh browser (cookie jar) per call, since the state cookie the login
    step sets is host-only and port-agnostic, so it rides along to both
    `localhost:8000` (the app) and `localhost:5556` (Dex) inside one jar
    without any manual attaching.
    """
    with _new_browser(base_url) as browser:
        authorization_url, state = _start_login(browser)
        dex_redirect = _submit_dex_login(browser, authorization_url)
        assert dex_redirect.status_code == 303, dex_redirect.text
        callback_url = dex_redirect.headers["location"]
        assert _CALLBACK in callback_url, callback_url
        assert f"state={state}" in callback_url, callback_url

        return browser.get(callback_url, follow_redirects=False)


def _find_oidc_user(api: httpx.Client) -> dict[str, Any]:
    """The fixture user's admin-API row, however many prior runs created it.

    A TextNode filter ILIKEs username and email, and the fixture email is
    unique to this suite, so exactly one row is expected every time.
    """
    filter_q = json.dumps({"type": "text", "value": OIDC_USER_EMAIL})
    response = api.get(
        "/api/v1/admin/users", params={"filter_q": filter_q, "limit": 500}
    )
    assert response.status_code == 200, response.text
    matches = [u for u in response.json()["data"] if u["email"] == OIDC_USER_EMAIL]
    assert len(matches) == 1, (
        f"expected exactly one admin-visible user with email {OIDC_USER_EMAIL!r}, "
        f"found {matches}"
    )
    return matches[0]


def _ensure_oidc_user_approved(api: httpx.Client) -> dict[str, Any]:
    """Approve the fixture user if it is still pending, otherwise leave it alone.

    Idempotent on purpose, a warm stack already approved it on a prior run,
    and re-approving an active user is not a state this suite needs to cover.
    """
    user = _find_oidc_user(api)
    if user["status"] != "pending":
        return user
    approved = api.post(f"/api/v1/admin/users/{user['id']}/approve")
    assert approved.status_code == 200, approved.text
    return approved.json()


def test_version_advertises_oidc(anon: httpx.Client) -> None:
    """The capability flags the SPA branches its login page on."""
    response = anon.get("/api/v1/version/")
    assert response.status_code == 200, response.text
    capabilities = response.json()["auth"]
    assert capabilities["oidc_enabled"] is True
    assert capabilities["oidc_provider_name"] == OIDC_PROVIDER_NAME


def test_callback_rejects_a_state_with_no_matching_cookie(
    anon: httpx.Client,
) -> None:
    """No state cookie at all is the simplest way to fail the state check.

    The callback route treats a missing, mismatched, or already-consumed
    state identically (`auth_oidc.py::callback`), so this one case stands in
    for all three, the browser never gets an IdP error mid-flow, it always
    lands on `/login?error=oidc_failed`.
    """
    response = anon.get(
        _CALLBACK,
        params={"code": "irrelevant", "state": "not-a-real-state"},
        follow_redirects=False,
    )
    assert response.status_code == 307, response.text
    assert response.headers["location"] == "/login?error=oidc_failed"


def test_oidc_login_provisions_then_approval_grants_a_working_session(
    base_url: str, api: httpx.Client
) -> None:
    """The full arc, JIT (or find), approve idempotently, log in as an active member.

    Split into three actions rather than one linear flow, since a warm stack
    may already have the fixture user approved from a prior run, the first
    login below then just logs it straight in instead of landing on
    `error=account_pending`. Either way, by the end a fresh login carries a session
    that authenticates as role `member`, status `active`. JIT-provisioned
    users never get the admin role.
    """
    first = _complete_oidc_login(base_url)
    assert first.status_code == 307, first.text
    first_location = first.headers["location"]
    # Freshly JIT-provisioned (still pending) or already approved (session
    # cookie set) are the only two legal outcomes here.
    assert (
        first_location == "/login?error=account_pending"
        or _SESSION_COOKIE in first.cookies
    ), f"unexpected first-login redirect: {first_location!r}"

    approved = _ensure_oidc_user_approved(api)
    assert approved["role"] == "member"
    assert approved["status"] == "active"

    second = _complete_oidc_login(base_url)
    assert second.status_code == 307, second.text
    assert "error=" not in second.headers["location"], second.headers["location"]
    session_cookie = second.cookies.get(_SESSION_COOKIE)
    assert session_cookie, "the callback did not set a session cookie on success"

    with httpx.Client(base_url=base_url, timeout=REQUEST_TIMEOUT) as authed:
        authed.cookies.set(_SESSION_COOKIE, session_cookie)
        me = authed.get("/api/v1/auth/me")
    assert me.status_code == 200, me.text
    body = me.json()
    assert body["email"] == OIDC_USER_EMAIL
    assert body["role"] == "member"
    assert body["status"] == "active"
