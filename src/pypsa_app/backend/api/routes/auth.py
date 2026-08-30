"""Authentication routes: setup, register, login, logout, me, password change."""

import logging
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Request,
    Response,
)
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional, get_db
from pypsa_app.backend.auth import session as session_module
from pypsa_app.backend.auth.authenticate import login_capable_user_exists
from pypsa_app.backend.auth.password import hash_password, verify_password
from pypsa_app.backend.auth.session import (
    attach_session_cookie,
    clear_session_cookie,
)
from pypsa_app.backend.models import User, UserRole
from pypsa_app.backend.ratelimit import get_limiter
from pypsa_app.backend.schemas.auth import (
    LoginRequest,
    PasswordChangeRequest,
    RegisterRequest,
    SetupRequest,
    UserResponse,
)
from pypsa_app.backend.services.email import send_new_user_pending_email
from pypsa_app.backend.settings import SESSION_COOKIE_NAME, settings

logger = logging.getLogger(__name__)
router = APIRouter()

# A wrong password and an unknown identifier answer with this exact body, so a
# probe cannot tell a missing account from a bad password.
_INVALID_CREDENTIALS = HTTPException(status_code=401, detail="Invalid credentials")

# Verified against when the identifier matches no user, so a missing account
# costs the same argon2 work as a wrong password and cannot be timed apart.
_DUMMY_HASH = hash_password("timing-equalizer")


def _sign_in(response: Response, user: User) -> None:
    """Open a session for the user and set the cookie on the response."""
    attach_session_cookie(response, user.id, base_url=settings.base_url)


@router.post("/setup", response_model=UserResponse, status_code=201)
@get_limiter().limit(settings.ratelimit_login)
def setup(
    request: Request,  # noqa: ARG001 required by the slowapi rate limiter
    body: SetupRequest,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Create the first admin while no login-capable user exists. 409 afterwards.

    The password-less system row from local mode does not count, so a reused
    database still reaches setup.
    """
    # Recheck inside the request's transaction. The unique constraints below are
    # the backstop against a concurrent same-username setup; two racing setups
    # with different usernames are left to the login rate limit.
    if login_capable_user_exists(db):
        raise HTTPException(status_code=409, detail="Setup has already been completed")

    user = User(
        username=body.username,
        email=body.email,
        password_hash=hash_password(body.password),
        role=UserRole.ADMIN,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as e:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="Setup has already been completed"
        ) from e
    db.refresh(user)

    _sign_in(response, user)
    return user


@router.post("/register", response_model=UserResponse, status_code=201)
@get_limiter().limit(settings.ratelimit_login)
def register(
    request: Request,  # noqa: ARG001 required by the slowapi rate limiter
    response: Response,  # noqa: ARG001 slowapi needs it to inject rate-limit headers
    body: RegisterRequest,
    background: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Register a pending account awaiting admin approval."""
    if not settings.auth_registration_enabled:
        raise HTTPException(status_code=403, detail="Registration is disabled")

    conflict = db.scalar(
        select(User).where(
            or_(User.username == body.username, User.email == body.email)
        )
    )
    if conflict is not None:
        raise HTTPException(
            status_code=409, detail="Username or email is already taken"
        )

    user = User(
        username=body.username,
        email=body.email,
        password_hash=hash_password(body.password),
        role=UserRole.PENDING,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as e:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="Username or email is already taken"
        ) from e
    db.refresh(user)

    # Notify admins out of band. A failed send must not fail the signup, so it
    # runs after the response and swallows its own errors.
    admin_emails = [
        e
        for e in db.scalars(
            select(User.email).where(
                User.role == UserRole.ADMIN, User.email.is_not(None)
            )
        )
        if e is not None
    ]
    if admin_emails:
        background.add_task(send_new_user_pending_email, admin_emails, user.username)

    return user


@router.post("/login", response_model=UserResponse)
@get_limiter().limit(settings.ratelimit_login)
def login(
    request: Request,  # noqa: ARG001 required by the slowapi rate limiter
    body: LoginRequest,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Sign in by username or email. 401 on bad creds, 403 for a pending user."""
    user = db.scalar(
        select(User).where(
            or_(User.username == body.identifier, User.email == body.identifier)
        )
    )
    if user is None or user.password_hash is None:
        # Still verify against a dummy hash so the timing matches a real miss.
        verify_password(body.password, _DUMMY_HASH)
        raise _INVALID_CREDENTIALS
    if not verify_password(body.password, user.password_hash):
        raise _INVALID_CREDENTIALS

    # Credentials are correct past this point, so a pending account is disclosed
    # only to whoever actually holds its password.
    if user.role == UserRole.PENDING:
        raise HTTPException(status_code=403, detail="pending")

    user.update_last_login()
    db.commit()

    _sign_in(response, user)
    return user


@router.post("/logout", status_code=204)
def logout(request: Request) -> Response:
    """Delete the session and clear the cookie. 204 either way."""
    session_id = request.cookies.get(SESSION_COOKIE_NAME)
    if session_id:
        session_module.get_session_store().delete_session(session_id)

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
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required")

    if user.password_hash is None or not verify_password(
        body.current_password, user.password_hash
    ):
        raise HTTPException(status_code=403, detail="Current password is incorrect")

    user.password_hash = hash_password(body.new_password)
    db.commit()

    # Log every other session for this user out, but keep the one that just
    # changed the password. A store outage must not undo the committed change.
    current_session_id = request.cookies.get(SESSION_COOKIE_NAME)
    try:
        session_module.get_session_store().delete_user_sessions(
            user.id, except_session_id=current_session_id
        )
    except session_module.STORE_TRANSIENT_ERRORS:
        logger.exception("Could not revoke other sessions after password change")

    return Response(status_code=204)
