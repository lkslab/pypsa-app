"""Build and install test settings."""

from pypsa_app.backend.settings import Settings, current, install


def settings_override(**overrides: object) -> Settings:
    """Install a Settings that keeps the explicit fields of the installed one
    and applies the overrides. A validation error propagates."""
    cur = current()
    explicit = {name: getattr(cur, name) for name in cur.model_fields_set}
    instance = Settings(**(explicit | overrides))
    install(instance)
    return instance
