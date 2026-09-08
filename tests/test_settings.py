"""Auth-related settings validation."""

import pytest
from pydantic import ValidationError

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


def test_concurrency_defaults() -> None:
    s = Settings()
    assert s.worker_concurrency == 2
    assert s.run_concurrency == 1


def test_run_concurrency_rejects_zero() -> None:
    with pytest.raises(ValidationError):
        Settings(run_concurrency=0)


def test_run_concurrency_rejects_non_integer() -> None:
    with pytest.raises(ValidationError):
        Settings(run_concurrency="many")
