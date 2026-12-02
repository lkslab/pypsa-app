"""Build and install test settings."""

from pypsa_app.backend.settings import Settings, install_overrides

# Dummy coordinates, as server mode requires a bucket nothing connects to.
BUCKET_SETTINGS: dict[str, str] = {
    "store_bucket_endpoint": "http://localhost:9000",
    "store_bucket_name": "store",
    "store_bucket_access_key_id": "testing",
    "store_bucket_secret_access_key": "testing",
}


def with_bucket(overrides: dict[str, object]) -> dict[str, object]:
    """`overrides` plus dummy bucket coordinates when they ask for server mode."""
    if overrides.get("mode") != "server":
        return overrides
    return {**BUCKET_SETTINGS, **overrides}


def settings_override(**overrides: object) -> Settings:
    """Install a Settings keeping the installed one's explicit fields plus the
    overrides."""
    return install_overrides(**with_bucket(overrides))


# The same coordinates as environment variables.
BUCKET_ENV: dict[str, str] = {k.upper(): v for k, v in BUCKET_SETTINGS.items()}
