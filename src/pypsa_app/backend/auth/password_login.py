"""Whether password login is offered, an auth decision over the runtime store."""

from sqlalchemy.orm import Session

from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.settings import settings


def password_login_enabled(db: Session) -> bool:
    """Whether password login is offered, on unless oidc_only, unless overridden.

    The override is a used escape hatch, an admin flips password login back
    on for an OIDC-only instance from the runtime store when the IdP is down.
    """
    if not settings.oidc_only:
        return True
    return (
        runtime_settings.get_value(db, runtime_settings.KEY_PASSWORD_LOGIN_OVERRIDE)
        == "true"
    )


def set_password_login_override(db: Session, enabled: bool) -> None:  # noqa: FBT001 the brief fixes the signature
    """Write the override row when enabled, delete it otherwise."""
    runtime_settings.set_value(
        db,
        runtime_settings.KEY_PASSWORD_LOGIN_OVERRIDE,
        "true" if enabled else None,
    )
