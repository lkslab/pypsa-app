"""JIT provisioning of a local user from a validated OIDC identity.

Pure service layer, no FastAPI or HTTP concerns. `resolve_oidc_user` is the
only entry point, consumed by `services/accounts/oidc_login.py`. Its two
refusals are coded `UnprocessableError`s the callback route turns into a
`/login?error=` redirect.
"""

import logging
import re
import secrets

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.oidc import OIDCIdentity
from pypsa_app.backend.errors import ErrorCode, UnprocessableError
from pypsa_app.backend.models import FederatedIdentity, User, UserRole, UserStatus
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

_USERNAME_DISALLOWED = re.compile(r"[^a-z0-9._-]")
_COLLISION_SUFFIX_BYTES = 2  # secrets.token_hex(2) -> 4 hex chars


class ProvisioningDisabledError(UnprocessableError):
    """No linked identity yet, and `oidc_jit_enabled` is off."""

    code = ErrorCode.PROVISIONING_DISABLED

    def __init__(self) -> None:
        super().__init__("Sign-ups via SSO are disabled.")


class EmailConflictError(UnprocessableError):
    """The identity's email belongs to an existing, unlinked account.

    Never auto-linked, since an IdP that can assert an arbitrary email must
    not be able to take over an existing local account by matching it.
    """

    code = ErrorCode.EMAIL_CONFLICT

    def __init__(self) -> None:
        super().__init__("An account with this email already exists.")


def _email_localpart(email: str | None) -> str | None:
    if not email:
        return None
    localpart = email.split("@", 1)[0]
    return localpart or None


def _derive_username(identity: OIDCIdentity) -> str:
    """`preferred_username`, else the email's localpart, else "user".

    Lowercased and stripped to `[a-z0-9._-]`, a candidate that sanitizes to
    nothing (e.g. an entirely non-ASCII preferred_username) also falls back
    to "user".
    """
    candidate = (
        identity.preferred_username or _email_localpart(identity.email) or "user"
    )
    sanitized = _USERNAME_DISALLOWED.sub("", candidate.lower())
    return sanitized or "user"


def _unique_username(db: Session, base: str) -> str:
    """`base`, or `base` + "-" + 4 hex chars if taken, retried until free."""
    username = base
    while db.scalar(select(User.id).where(User.username == username)) is not None:
        username = f"{base}-{secrets.token_hex(_COLLISION_SUFFIX_BYTES)}"
    return username


def _is_initial_admin(identity: OIDCIdentity) -> bool:
    """Whether `oidc_initial_admin` names this identity.

    Exact match on subject, case-insensitive match on email, since the
    setting holds whichever of the two the operator had on hand when
    configuring it.
    """
    initial_admin = settings.oidc_initial_admin
    if not initial_admin:
        return False
    if initial_admin == identity.subject:
        return True
    return identity.email is not None and initial_admin.casefold() == (
        identity.email.casefold()
    )


def resolve_oidc_user(db: Session, identity: OIDCIdentity) -> User:
    """Map a validated OIDC identity to a local user, provisioning if needed.

    A previously linked (issuer, subject) always wins and is never re-checked
    against email, since the link is the identity, not whatever email the
    IdP hands back this time around.
    """
    row = db.execute(
        select(FederatedIdentity, User)
        .join(User, User.id == FederatedIdentity.user_id)
        .where(
            FederatedIdentity.issuer == identity.issuer,
            FederatedIdentity.subject == identity.subject,
        )
    ).first()
    if row is not None:
        federated_identity: FederatedIdentity
        user: User
        federated_identity, user = row
        user.update_last_login()
        federated_identity.last_login = user.last_login
        db.commit()
        db.refresh(user)
        return user

    if not settings.oidc_jit_enabled:
        raise ProvisioningDisabledError

    if identity.email is not None:
        conflict = db.scalar(select(User).where(User.email == identity.email))
        if conflict is not None:
            raise EmailConflictError

    initial_admin = _is_initial_admin(identity)
    role = UserRole.ADMIN if initial_admin else UserRole.MEMBER
    status = UserStatus.ACTIVE if initial_admin else UserStatus.PENDING
    user = User(
        username=_unique_username(db, _derive_username(identity)),
        email=identity.email,
        password_hash=None,
        role=role,
        status=status,
    )
    db.add(user)
    db.flush()

    db.add(
        FederatedIdentity(
            user_id=user.id,
            issuer=identity.issuer,
            subject=identity.subject,
        )
    )
    db.commit()
    db.refresh(user)
    logger.info(
        "OIDC JIT-provisioned a new user",
        extra={"user_id": str(user.id), "role": role.value, "status": status.value},
    )
    return user
