"""Whether password login is offered, an auth decision over the settings."""

from pypsa_app.backend.settings import settings


def password_login_enabled() -> bool:
    """Whether password login is offered, on unless `oidc_only` is set."""
    return not settings.oidc_only
