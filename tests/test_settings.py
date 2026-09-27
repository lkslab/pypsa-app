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


def test_resolved_run_runtime_uses_run_runtime_in_server_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VM_IMAGE", "ghcr.io/example/runner:latest")
    monkeypatch.setenv("VM_PIXI_CACHE_DIR", "/data/pixi-cache")
    s = Settings(**_auth_kwargs(run_runtime="microvm"))
    assert s.resolved_run_runtime == "microvm"


def test_resolved_run_runtime_server_mode_defaults_to_disabled() -> None:
    s = Settings(**_auth_kwargs())
    assert s.resolved_run_runtime == "disabled"


def test_microvm_run_runtime_without_vm_image_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VM_PIXI_CACHE_DIR", "/data/pixi-cache")
    with pytest.raises(ValueError, match="VM_IMAGE"):
        Settings(**_auth_kwargs(run_runtime="microvm"))


def test_microvm_run_runtime_without_pixi_cache_dir_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VM_IMAGE", "ghcr.io/example/runner:latest")
    with pytest.raises(ValueError, match="VM_PIXI_CACHE_DIR"):
        Settings(**_auth_kwargs(run_runtime="microvm"))


def test_microvm_run_runtime_with_required_fields_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VM_IMAGE", "ghcr.io/example/runner:latest")
    monkeypatch.setenv("VM_PIXI_CACHE_DIR", "/data/pixi-cache")
    s = Settings(**_auth_kwargs(run_runtime="microvm"))
    assert s.run_runtime == "microvm"


def test_non_microvm_run_runtime_does_not_require_vm_image_or_pixi_cache_dir() -> None:
    s = Settings(**_auth_kwargs(run_runtime="unsafe-process"))
    assert s.run_runtime == "unsafe-process"


def test_server_mode_validates_vm_settings_even_off_microvm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Server mode builds `VmSettings()` at boot regardless of `run_runtime`,
    so a malformed `VM_*` value fails there instead of surfacing later as a
    raw pydantic error on the worker's first run dispatch."""
    monkeypatch.setenv("VM_CACHE_DIR", "relative/cache")
    with pytest.raises(ValueError, match="VM_CACHE_DIR must be an absolute path"):
        Settings(**_auth_kwargs(run_runtime="unsafe-process"))


def test_relative_vm_pixi_cache_dir_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VM_IMAGE", "ghcr.io/example/runner:latest")
    monkeypatch.setenv("VM_PIXI_CACHE_DIR", "relative/pixi-cache")
    with pytest.raises(ValueError, match="VM_PIXI_CACHE_DIR must be an absolute path"):
        Settings(**_auth_kwargs(run_runtime="microvm"))


def test_relative_vm_download_cache_dir_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VM_IMAGE", "ghcr.io/example/runner:latest")
    monkeypatch.setenv("VM_PIXI_CACHE_DIR", "/data/pixi-cache")
    monkeypatch.setenv("VM_DOWNLOAD_CACHE_DIR", "relative/download-cache")
    with pytest.raises(
        ValueError, match="VM_DOWNLOAD_CACHE_DIR must be an absolute path"
    ):
        Settings(**_auth_kwargs(run_runtime="microvm"))


def test_absolute_vm_cache_dirs_are_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VM_IMAGE", "ghcr.io/example/runner:latest")
    monkeypatch.setenv("VM_PIXI_CACHE_DIR", "/data/pixi-cache")
    monkeypatch.setenv("VM_DOWNLOAD_CACHE_DIR", "/data/download-cache")
    s = Settings(**_auth_kwargs(run_runtime="microvm"))
    assert s.run_runtime == "microvm"


# --- VM_* in local mode ----------------------------------------------------


def test_local_mode_rejects_an_explicitly_set_vm_image(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`VM_*` has no Settings field of its own, so the server-only matrix
    (`SERVER_ONLY_FIELDS`) can't see it; `validate_mode_matrix` builds a
    `VmSettings()` itself and rejects any field it reports explicitly set."""
    monkeypatch.setenv("VM_IMAGE", "ghcr.io/example/runner:latest")
    with pytest.raises(ValueError, match=r"VM_IMAGE.*MODE=local"):
        Settings()


def test_local_mode_is_fine_with_no_vm_env_set() -> None:
    s = Settings()
    assert s.mode == "local"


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
