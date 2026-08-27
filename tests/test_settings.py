"""Auth-related settings validation."""

import pytest

from pypsa_app.backend.settings import Settings

POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://localhost:6379/0"


def _auth_kwargs(**overrides: object) -> dict[str, object]:
    """A fully valid auth-enabled configuration, with per-test overrides."""
    base: dict[str, object] = {
        "mode": "server",
        "database_url": POSTGRES_URL,
        "redis_url": REDIS_URL,
    }
    base.update(overrides)
    return base


def test_defaults_keep_auth_and_registration_disabled() -> None:
    s = Settings()
    assert s.auth_enabled is False
    assert s.auth_registration_enabled is False
    assert s.demo_mode is False
    assert s.demo_username == "demo"


def test_auth_enabled_with_full_stack_is_accepted() -> None:
    s = Settings(**_auth_kwargs())
    assert s.auth_enabled is True


def test_auth_enabled_with_sqlite_raises() -> None:
    with pytest.raises(ValueError, match="postgresql"):
        Settings(**_auth_kwargs(database_url="sqlite:////tmp/x.db"))


def test_auth_enabled_without_redis_raises() -> None:
    with pytest.raises(ValueError, match="REDIS_URL"):
        Settings(**_auth_kwargs(redis_url=None))


def test_registration_without_auth_raises() -> None:
    with pytest.raises(ValueError, match="AUTH_REGISTRATION_ENABLED"):
        Settings(auth_registration_enabled=True)


def test_registration_with_auth_is_accepted() -> None:
    s = Settings(**_auth_kwargs(auth_registration_enabled=True))
    assert s.auth_registration_enabled is True


def test_demo_mode_without_auth_raises() -> None:
    with pytest.raises(ValueError, match="DEMO_MODE requires AUTH_ENABLED"):
        Settings(demo_mode=True, database_url=POSTGRES_URL)


def test_demo_mode_with_auth_is_accepted() -> None:
    s = Settings(**_auth_kwargs(demo_mode=True))
    assert s.demo_mode is True
