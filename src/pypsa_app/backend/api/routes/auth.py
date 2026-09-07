"""Authentication routes: setup, register, login, logout, me, password change."""

from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Request,
    Response,
)
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional, get_db
from pypsa_app.backend.auth.session import (
    attach_session_cookie,
    clear_session_cookie,
)
from pypsa_app.backend.models import User
from pypsa_app.backend.ratelimit import rate_limit_login
from pypsa_app.backend.schemas.auth import (
    LoginRequest,
    PasswordChangeRequest,
    RegisterRequest,
    SetupRequest,
    UserResponse,
)
from pypsa_app.backend.services import auth as auth_service
from pypsa_app.backend.services.email import send_new_user_pending_email
from pypsa_app.backend.services.runtime_settings import password_login_enabled
from pypsa_app.backend.settings import SESSION_COOKIE_NAME, settings

router = APIRouter()


def _require_password_login(db: Session) -> None:
    """403 the password routes when the instance is OIDC-only and unoverridden.

    Logout and /me stay reachable either way, only the routes that create or
    verify a password go through this.
    """
    if not password_login_enabled(db):
        raise HTTPException(status_code=403, detail="Password login is disabled")


def _sign_in(response: Response, user: User) -> None:
    """Open a session for the user and set the cookie on the response."""
    attach_session_cookie(response, user.id, base_url=settings.base_url)


@router.post(
    "/setup",
    response_model=UserResponse,
    status_code=201,
    dependencies=[Depends(rate_limit_login)],
)
def setup(
    body: SetupRequest,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Create the first admin while no login-capable user exists. 409 afterwards.

    The password-less system row from local mode does not count, so a reused
    database still reaches setup.
    """
    _require_password_login(db)
    user = auth_service.setup(db, body)
    _sign_in(response, user)
    return user


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=201,
    dependencies=[Depends(rate_limit_login)],
)
def register(
    body: RegisterRequest,
    background: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Register a pending account awaiting admin approval."""
    _require_password_login(db)
    result = auth_service.register(db, body)

    # Notify admins out of band. A failed send must not fail the signup, so it
    # runs after the response and swallows its own errors.
    if result.admin_emails:
        background.add_task(
            send_new_user_pending_email, result.admin_emails, result.user.username
        )

    return result.user


@router.post(
    "/login", response_model=UserResponse, dependencies=[Depends(rate_limit_login)]
)
def login(
    body: LoginRequest,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Sign in by username or email. 401 on bad creds, 403 for a pending user."""
    _require_password_login(db)
    user = auth_service.login(db, body)
    _sign_in(response, user)
    return user


@router.post("/logout", status_code=204)
def logout(request: Request) -> Response:
    """Delete the session and clear the cookie. 204 either way."""
    auth_service.sign_out(request.cookies.get(SESSION_COOKIE_NAME))

    response = Response(status_code=204)
    clear_session_cookie(response, base_url=settings.base_url)
    return response


@router.get("/me", response_model=UserResponse)
def me(user: Annotated[User | None, Depends(get_current_user_optional)]) -> User:
    """The signed-in user, or 401. Never 400."""
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return user


@router.put("/password", status_code=204)
def change_password(
    request: Request,
    body: PasswordChangeRequest,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User | None, Depends(get_current_user_optional)],
) -> Response:
    """Change the signed-in user's password. 403 on a wrong current password."""
    _require_password_login(db)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required")

    auth_service.change_password(
        db,
        user,
        body.current_password,
        body.new_password,
        keep_session_id=request.cookies.get(SESSION_COOKIE_NAME),
    )

    return Response(status_code=204)
