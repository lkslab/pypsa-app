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


# --- Run runtime ----------------------------------------------------------


def test_run_runtime_defaults_to_disabled() -> None:
    s = Settings()
    assert s.run_runtime == "disabled"


def test_run_runtime_rejects_unknown_literal() -> None:
    with pytest.raises(ValidationError):
        Settings(**_auth_kwargs(run_runtime="gvisor"))


def test_resolved_run_runtime_pins_local_mode_to_unsafe_process() -> None:
    s = Settings()
    assert s.is_local is True
    assert s.run_runtime == "disabled"
    assert s.resolved_run_runtime == "unsafe-process"


def test_resolved_run_runtime_uses_run_runtime_in_server_mode() -> None:
    s = Settings(
        **_auth_kwargs(
            run_runtime="microvm",
            run_vm_image="ghcr.io/example/runner:latest",
            run_pixi_cache_dir="/data/pixi-cache",
        )
    )
    assert s.resolved_run_runtime == "microvm"


def test_resolved_run_runtime_server_mode_defaults_to_disabled() -> None:
    s = Settings(**_auth_kwargs())
    assert s.resolved_run_runtime == "disabled"


def test_microvm_run_runtime_without_vm_image_raises() -> None:
    with pytest.raises(ValueError, match="RUN_VM_IMAGE"):
        Settings(
            **_auth_kwargs(run_runtime="microvm", run_pixi_cache_dir="/data/pixi-cache")
        )


def test_microvm_run_runtime_without_pixi_cache_dir_raises() -> None:
    with pytest.raises(ValueError, match="RUN_PIXI_CACHE_DIR"):
        Settings(
            **_auth_kwargs(
                run_runtime="microvm",
                run_vm_image="ghcr.io/example/runner:latest",
            )
        )


def test_microvm_run_runtime_with_required_fields_is_accepted() -> None:
    s = Settings(
        **_auth_kwargs(
            run_runtime="microvm",
            run_vm_image="ghcr.io/example/runner:latest",
            run_pixi_cache_dir="/data/pixi-cache",
        )
    )
    assert s.run_runtime == "microvm"


def test_non_microvm_run_runtime_does_not_require_vm_image_or_pixi_cache_dir() -> None:
    s = Settings(**_auth_kwargs(run_runtime="unsafe-process"))
    assert s.run_vm_image is None
    assert s.run_pixi_cache_dir is None


def test_relative_run_pixi_cache_dir_raises() -> None:
    with pytest.raises(ValueError, match="RUN_PIXI_CACHE_DIR must be an absolute path"):
        Settings(
            **_auth_kwargs(
                run_runtime="microvm",
                run_vm_image="ghcr.io/example/runner:latest",
                run_pixi_cache_dir="relative/pixi-cache",
            )
        )


def test_relative_run_download_cache_dir_raises() -> None:
    with pytest.raises(
        ValueError, match="RUN_DOWNLOAD_CACHE_DIR must be an absolute path"
    ):
        Settings(
            **_auth_kwargs(
                run_runtime="microvm",
                run_vm_image="ghcr.io/example/runner:latest",
                run_pixi_cache_dir="/data/pixi-cache",
                run_download_cache_dir="relative/download-cache",
            )
        )


def test_absolute_run_cache_dirs_are_accepted() -> None:
    s = Settings(
        **_auth_kwargs(
            run_runtime="microvm",
            run_vm_image="ghcr.io/example/runner:latest",
            run_pixi_cache_dir="/data/pixi-cache",
            run_download_cache_dir="/data/download-cache",
        )
    )
    assert s.run_pixi_cache_dir == "/data/pixi-cache"
    assert s.run_download_cache_dir == "/data/download-cache"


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
