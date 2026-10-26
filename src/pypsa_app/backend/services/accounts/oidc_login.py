"""The OIDC login as a service: begin at the IdP, complete into an active user."""

from sqlalchemy.orm import Session

from pypsa_app.backend.auth.federation import resolve_oidc_user
from pypsa_app.backend.auth.oidc import get_oidc_client
from pypsa_app.backend.models import User
from pypsa_app.backend.services.accounts.auth import record_login, require_active
from pypsa_app.backend.settings import API_V1_PREFIX, settings

__all__ = ["begin_login", "callback_redirect_uri", "complete_login"]


def callback_redirect_uri() -> str:
    """The fixed, absolute callback URL registered with the IdP."""
    return f"{settings.base_url.rstrip('/')}{API_V1_PREFIX}/auth/oidc/callback"


def begin_login(next_path: str) -> tuple[str, str]:
    """Start a login, returning the IdP's authorization URL and the flow state."""
    return get_oidc_client().build_login_redirect(callback_redirect_uri(), next_path)


def complete_login(db: Session, code: str, state: str) -> tuple[User, str]:
    """Finish a login, returning the active user and the path to land on.

    Every refusal is a coded `DomainError`. No session is opened here.
    """
    identity, next_path = get_oidc_client().complete_login(
        code, state, callback_redirect_uri()
    )
    user = require_active(resolve_oidc_user(db, identity))
    record_login(db, user)
    return user, next_path
