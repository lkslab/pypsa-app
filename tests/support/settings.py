"""Build and install test settings."""

from pypsa_app.backend.settings import Settings, install_overrides


def settings_override(**overrides: object) -> Settings:
    """Install a Settings that keeps the explicit fields of the installed one
    and applies the overrides. A validation error propagates."""
    return install_overrides(**overrides)
