"""Auth-related settings validation."""

from pathlib import Path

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


def test_local_mode_serves_itself_at_the_cli_bind_address() -> None:
    """Not the Vite dev server: the agent's tools call the app API at base_url."""
    assert Settings().base_url == "http://127.0.0.1:8000"
    assert (
        Settings(base_url="http://127.0.0.1:9100").base_url == "http://127.0.0.1:9100"
    )


def test_server_mode_keeps_the_dev_server_default() -> None:
    assert Settings(**_auth_kwargs()).base_url == "http://localhost:5173"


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


# --- OIDC ---------------------------------------------------------------


def test_oidc_disabled_by_default() -> None:
    s = Settings()
    assert s.oidc_enabled is False


def test_partial_oidc_config_raises() -> None:
    with pytest.raises(ValueError, match="OIDC_ISSUER_URL"):
        Settings(**_auth_kwargs(oidc_issuer_url="https://issuer.example"))


def test_partial_oidc_config_missing_secret_raises() -> None:
    with pytest.raises(ValueError, match="OIDC_ISSUER_URL"):
        Settings(
            **_auth_kwargs(
                oidc_issuer_url="https://issuer.example",
                oidc_client_id="client",
            )
        )


def test_oidc_only_without_oidc_raises() -> None:
    with pytest.raises(ValueError, match="OIDC_ONLY"):
        Settings(**_auth_kwargs(oidc_only=True))


def test_full_oidc_config_is_accepted_and_enabled() -> None:
    s = Settings(
        **_auth_kwargs(
            oidc_issuer_url="https://issuer.example",
            oidc_client_id="client",
            oidc_client_secret="secret",
        )
    )
    assert s.oidc_enabled is True


def test_oidc_only_with_full_oidc_config_is_accepted() -> None:
    s = Settings(
        **_auth_kwargs(
            oidc_issuer_url="https://issuer.example",
            oidc_client_id="client",
            oidc_client_secret="secret",
            oidc_only=True,
        )
    )
    assert s.oidc_only is True


def test_oidc_fields_are_server_only() -> None:
    with pytest.raises(ValueError, match="server-mode setting"):
        Settings(
            oidc_issuer_url="https://issuer.example",
            oidc_client_id="client",
            oidc_client_secret="secret",
            oidc_provider_name="Acme SSO",
            oidc_jit_enabled=False,
            oidc_only=True,
            oidc_initial_admin="admin@example.com",
        )


def test_unpinned_knowledge_requires_a_directory() -> None:
    with pytest.raises(ValueError, match="requires KNOWLEDGE_DIR"):
        Settings(knowledge_pinned=False)


def test_unpinned_knowledge_with_a_directory_is_accepted(tmp_path: Path) -> None:
    s = Settings(knowledge_pinned=False, knowledge_dir=str(tmp_path))
    assert s.knowledge_path == tmp_path
