"""OIDC login/callback routes, the redirect dance and JIT-provisioning wiring.

Mounted only when `settings.auth_enabled and settings.oidc_enabled` (main.py).
Both routes always answer with a redirect, never a JSON error, since the
browser is mid-navigation for the whole flow. Failures redirect to the SPA's
`/login` with an `error=` query param the frontend renders a message for.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.auth.federation import (
    EmailConflictError,
    ProvisioningDisabledError,
    resolve_oidc_user,
)
from pypsa_app.backend.auth.oidc import OIDCError, get_oidc_client
from pypsa_app.backend.auth.session import _cookie_secure, attach_session_cookie
from pypsa_app.backend.errors import ErrorCode
from pypsa_app.backend.models import User
from pypsa_app.backend.ratelimit import rate_limit_login
from pypsa_app.backend.services.accounts import auth as auth_service
from pypsa_app.backend.settings import API_V1_PREFIX, settings

logger = logging.getLogger(__name__)

router = APIRouter()

STATE_COOKIE_NAME = "pypsa_oidc_state"
_STATE_COOKIE_MAX_AGE = 600
_LOGIN_PATH = "/login"


def _callback_redirect_uri() -> str:
    """The fixed, absolute callback URL registered with the IdP."""
    return f"{settings.base_url.rstrip('/')}{API_V1_PREFIX}/auth/oidc/callback"


def _safe_next_path(next_path: str | None) -> str:
    """A relative path starting with `/` and not `//`, `/` otherwise.

    Rejects absolute and protocol-relative targets, so a crafted `next` can
    never send a signed-in browser off the app's own origin. A backslash is
    rejected too, since browsers normalize a leading `/\\` the same as `//`,
    so `/\\evil.com` is protocol-relative in practice even though it passes
    the plain `//` check.
    """
    if (
        next_path
        and next_path.startswith("/")
        and not next_path.startswith("//")
        and "\\" not in next_path
    ):
        return next_path
    return "/"


def _redirect_with_state_cookie_cleared(url: str) -> RedirectResponse:
    response = RedirectResponse(url=url, status_code=307)
    response.delete_cookie(key=STATE_COOKIE_NAME, path="/")
    return response


def _error_redirect(error: str) -> RedirectResponse:
    return _redirect_with_state_cookie_cleared(f"{_LOGIN_PATH}?error={error}")


@router.get("/login", dependencies=[Depends(rate_limit_login)])
def login(next: str | None = None) -> RedirectResponse:  # noqa: A002 query param name is API surface
    """Start a login, redirecting to the IdP with the flow's state in a cookie."""
    next_path = _safe_next_path(next)
    client = get_oidc_client()
    try:
        authorization_url, state = client.build_login_redirect(
            _callback_redirect_uri(), next_path
        )
    except OIDCError:
        return _error_redirect("oidc")

    response = RedirectResponse(url=authorization_url, status_code=307)
    response.set_cookie(
        key=STATE_COOKIE_NAME,
        value=state,
        httponly=True,
        secure=_cookie_secure(settings.base_url),
        samesite="lax",
        max_age=_STATE_COOKIE_MAX_AGE,
    )
    return response


_STATUS_ERROR_CODES = {
    ErrorCode.ACCOUNT_PENDING: "pending",
    ErrorCode.ACCOUNT_DISABLED: "disabled",
}


def _resolve_or_error_code(
    db: Session, code: str, state: str, redirect_uri: str
) -> tuple[User, str] | str:
    """Complete the flow and resolve a user, or the `error=` code to redirect with."""
    client = get_oidc_client()
    try:
        identity, next_path = client.complete_login(code, state, redirect_uri)
    except OIDCError:
        return "oidc"

    try:
        user = resolve_oidc_user(db, identity)
    except ProvisioningDisabledError:
        return "jit_disabled"
    except EmailConflictError:
        return "email_conflict"

    try:
        user = auth_service.require_active(user)
    except (auth_service.AccountPendingError, auth_service.AccountDisabledError) as e:
        return _STATUS_ERROR_CODES[e.code]

    return user, next_path


@router.get("/callback")
def callback(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Finish a login, exchanging the code, resolving the user, opening a session."""
    cookie_state = request.cookies.get(STATE_COOKIE_NAME)
    if error or not code or not state or not cookie_state or state != cookie_state:
        logger.warning(
            "OIDC callback rejected", extra={"idp_error": error or "state_mismatch"}
        )
        return _error_redirect("oidc")

    result = _resolve_or_error_code(db, code, state, _callback_redirect_uri())
    if isinstance(result, str):
        return _error_redirect(result)

    user, next_path = result
    response = _redirect_with_state_cookie_cleared(_safe_next_path(next_path))
    attach_session_cookie(response, user.id, base_url=settings.base_url)
    auth_service.record_login(db, user)
    return response
