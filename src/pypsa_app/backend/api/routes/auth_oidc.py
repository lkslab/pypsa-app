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

from pypsa_app.backend.api.cookies import (
    attach_session_cookie,
    attach_state_cookie,
    clear_state_cookie,
    request_state,
)
from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.ratelimit import rate_limit_login
from pypsa_app.backend.errors import DomainError, ErrorCode
from pypsa_app.backend.services.accounts import oidc_login

logger = logging.getLogger(__name__)

router = APIRouter()

_LOGIN_PATH = "/login"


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
    return clear_state_cookie(response)


def _error_redirect(code: ErrorCode | None) -> RedirectResponse:
    return _redirect_with_state_cookie_cleared(
        f"{_LOGIN_PATH}?error={code or ErrorCode.OIDC_FAILED}"
    )


@router.get("/login", dependencies=[Depends(rate_limit_login)])
def login(next: str | None = None) -> RedirectResponse:  # noqa: A002 query param name is API surface
    """Start a login, redirecting to the IdP with the flow's state in a cookie."""
    try:
        authorization_url, state = oidc_login.begin_login(_safe_next_path(next))
    except DomainError as e:
        return _error_redirect(e.code)

    response = RedirectResponse(url=authorization_url, status_code=307)
    return attach_state_cookie(response, state)


@router.get("/callback")
def callback(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Finish a login, exchanging the code, resolving the user, opening a session."""
    cookie_state = request_state(request)
    if error or not code or not state or not cookie_state or state != cookie_state:
        logger.warning(
            "OIDC callback rejected", extra={"idp_error": error or "state_mismatch"}
        )
        return _error_redirect(ErrorCode.OIDC_FAILED)

    try:
        user, next_path = oidc_login.complete_login(db, code, state)
    except DomainError as e:
        return _error_redirect(e.code)

    response = _redirect_with_state_cookie_cleared(_safe_next_path(next_path))
    return attach_session_cookie(response, user.id)
