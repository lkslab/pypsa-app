"""Authentication routes: setup, register, login, logout, me, password change."""

from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Request,
    Response,
)
from sqlalchemy.orm import Session

from pypsa_app.backend.api.cookies import (
    attach_session_cookie,
    clear_session_cookie,
    request_session_id,
)
from pypsa_app.backend.api.deps import get_current_user_optional, get_db
from pypsa_app.backend.api.ratelimit import rate_limit_login
from pypsa_app.backend.errors import ForbiddenError
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.auth import (
    LoginRequest,
    PasswordChangeRequest,
    RegisterRequest,
    SetupRequest,
    UserResponse,
)
from pypsa_app.backend.services.accounts import auth as auth_service
from pypsa_app.backend.services.accounts.email import send_new_user_pending_email
from pypsa_app.backend.services.accounts.password_login import password_login_enabled
from pypsa_app.backend.services.accounts.users import user_response

router = APIRouter()


def _require_password_login() -> None:
    """403 the password routes when the instance is OIDC-only and unoverridden.

    Logout and /me stay reachable either way, only the routes that create or
    verify a password go through this.
    """
    if not password_login_enabled():
        msg = "Password login is disabled"
        raise ForbiddenError(msg)


def _sign_in(response: Response, user: User) -> None:
    """Open a session for the user and set the cookie on the response."""
    attach_session_cookie(response, user.id)


@router.post(
    "/setup",
    status_code=201,
    dependencies=[Depends(rate_limit_login)],
)
def setup(
    body: SetupRequest,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> UserResponse:
    """Create the first admin while no login-capable user exists. 409 afterwards.

    The password-less system row from local mode does not count, so a reused
    database still reaches setup. A federated admin does count.
    """
    _require_password_login()
    user = auth_service.setup(db, body)
    _sign_in(response, user)
    return user_response(user)


@router.post(
    "/register",
    status_code=201,
    dependencies=[Depends(rate_limit_login)],
)
def register(
    body: RegisterRequest,
    background: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
) -> UserResponse:
    """Register a pending account awaiting admin approval."""
    _require_password_login()
    result = auth_service.register(db, body)

    # Notify admins out of band. A failed send must not fail the signup, so it
    # runs after the response and swallows its own errors.
    if result.admin_emails:
        background.add_task(
            send_new_user_pending_email, result.admin_emails, result.user.username
        )

    return user_response(result.user)


@router.post("/login", dependencies=[Depends(rate_limit_login)])
def login(
    body: LoginRequest,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> UserResponse:
    """Sign in by username or email. 401 on bad creds, 403 for a pending user."""
    _require_password_login()
    user = auth_service.login(db, body)
    _sign_in(response, user)
    return user_response(user)


@router.post("/logout", status_code=204)
def logout(request: Request) -> Response:
    """Delete the session and clear the cookie. 204 either way."""
    auth_service.sign_out(request_session_id(request))

    response = Response(status_code=204)
    clear_session_cookie(response)
    return response


@router.get("/me")
def me(
    user: Annotated[User | None, Depends(get_current_user_optional)],
) -> UserResponse:
    """The signed-in user, 401 when signed out, 403 for an inactive account."""
    return user_response(auth_service.require_active(user))


@router.put("/password", status_code=204)
def change_password(
    request: Request,
    body: PasswordChangeRequest,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User | None, Depends(get_current_user_optional)],
) -> Response:
    """Change the signed-in user's password. 403 on a wrong current password."""
    _require_password_login()
    signed_in = auth_service.require_active(user)

    auth_service.change_password(
        db,
        signed_in,
        body.current_password,
        body.new_password,
        keep_session_id=request_session_id(request),
    )

    return Response(status_code=204)
