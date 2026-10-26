"""The session and state cookie helpers, on a bare Response."""

import uuid

import pytest
from fastapi import Response

from pypsa_app.backend.api import cookies
from pypsa_app.backend.settings import SESSION_COOKIE_NAME


class _Store:
    def create_session(self, user_id: uuid.UUID) -> str:
        return "sid"


@pytest.mark.parametrize(
    ("base_url", "secure"),
    [
        ("http://localhost:8000", False),
        ("http://127.0.0.1", False),
        ("http://[::1]:8000", False),
        ("https://app.example.com", True),
    ],
)
def test_cookies_are_secure_off_localhost(base_url: str, *, secure: bool) -> None:
    assert cookies.cookie_secure(base_url) is secure


def test_attach_session_cookie(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cookies, "get_session_store", lambda: _Store())
    res = cookies.attach_session_cookie(Response(), uuid.uuid4())
    header = res.headers["set-cookie"].lower()
    assert f"{SESSION_COOKIE_NAME}=sid" in header
    assert "httponly" in header
    assert "samesite=lax" in header
    assert "max-age" not in header


def test_clear_session_cookie_keeps_attributes() -> None:
    header = cookies.clear_session_cookie(Response()).headers["set-cookie"].lower()
    assert f"{SESSION_COOKIE_NAME}=" in header
    assert "httponly" in header
    assert "samesite=lax" in header
    assert "max-age=0" in header


def test_state_cookie_lives_ten_minutes() -> None:
    header = cookies.attach_state_cookie(Response(), "abc").headers["set-cookie"]
    assert f"{cookies.STATE_COOKIE_NAME}=abc" in header
    assert "Max-Age=600" in header
    assert "HttpOnly" in header


def test_clear_state_cookie_deletes_it() -> None:
    header = cookies.clear_state_cookie(Response()).headers["set-cookie"]
    assert header.startswith(f"{cookies.STATE_COOKIE_NAME}=")
    assert "Max-Age=0" in header
