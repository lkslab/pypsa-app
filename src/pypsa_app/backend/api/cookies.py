"""The session and OIDC state cookies, the HTTP face of identity."""

from urllib.parse import urlparse
from uuid import UUID

from fastapi import Request, Response

from pypsa_app.backend.auth.session import get_session_store
from pypsa_app.backend.settings import SESSION_COOKIE_NAME, settings

STATE_COOKIE_NAME = "pypsa_oidc_state"
STATE_COOKIE_MAX_AGE = 600


def cookie_secure(base_url: str) -> bool:
    """Whether a cookie must be Secure. Off only for localhost dev."""
    is_localhost = urlparse(base_url).hostname in ("localhost", "127.0.0.1", "::1")
    return not is_localhost


def request_session_id(request: Request) -> str | None:
    """The session id the request's cookie carries, if any."""
    return request.cookies.get(SESSION_COOKIE_NAME)


def attach_session_cookie[R: Response](response: R, user_id: UUID) -> R:
    """Set the session cookie, with no Max-Age so the Redis TTL is the sole expiry."""
    session_id = get_session_store().create_session(user_id)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_id,
        httponly=True,
        secure=cookie_secure(settings.base_url),
        samesite="lax",
    )
    return response


def clear_session_cookie[R: Response](response: R) -> R:
    """Delete the session cookie with the same attributes attach set."""
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        secure=cookie_secure(settings.base_url),
        samesite="lax",
    )
    return response


def attach_state_cookie[R: Response](response: R, state: str) -> R:
    """Carry the OIDC flow's state to the callback for ten minutes."""
    response.set_cookie(
        key=STATE_COOKIE_NAME,
        value=state,
        httponly=True,
        secure=cookie_secure(settings.base_url),
        samesite="lax",
        max_age=STATE_COOKIE_MAX_AGE,
    )
    return response


def clear_state_cookie[R: Response](response: R) -> R:
    """Drop the state cookie once the callback has used or refused it."""
    response.delete_cookie(key=STATE_COOKIE_NAME, path="/")
    return response


def request_state(request: Request) -> str | None:
    """The OIDC state the request's cookie carries, if any."""
    return request.cookies.get(STATE_COOKIE_NAME)
