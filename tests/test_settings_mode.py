"""MODE field and the local/server validity matrix."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from pypsa_app.backend.settings import LOCAL_APP_URL_ENV, SERVER_ONLY_FIELDS, Settings

POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://localhost:6379/0"

EXPECTED_SERVER_ONLY = {
    "auth_registration_enabled",
    "auth_registration_approval",
    "oidc_issuer_url",
    "oidc_client_id",
    "oidc_client_secret",
    "oidc_provider_name",
    "oidc_jit_enabled",
    "oidc_only",
    "oidc_initial_admin",
    "session_ttl",
    "database_url",
    "db_reset_on_drift",
    "base_url",
    "cors_origins",
    "projects_root",
    "max_upload_size_mb",
    "run_sync_interval",
    "run_max_queue_age",
    "run_max_duration",
    "run_vm_slots",
    "run_runtime",
    "callback_url_allowed_domains",
    "prefect_api_url",
    "agent_service_url",
    "agent_service_secret",
    "agent_app_url",
    "agent_llm_api_key",
    "agent_llm_base_url",
    "agent_turn_timeout",
    "agent_exec_runtime",
    "agent_exec_timeout",
    "agent_exec_output_cap",
    "agent_exec_python",
    "agent_dryrun_timeout",
    "knowledge_repo_token",
    "redis_url",
    "chart_cache_ttl",
    "ratelimit_enabled",
    "ratelimit_default",
    "ratelimit_login",
    "ratelimit_expensive",
    "trust_cloudflare_ip",
    "smtp_host",
    "smtp_port",
    "smtp_username",
    "smtp_password",
    "smtp_use_tls",
    "smtp_from_address",
    "sentry_dsn",
    "sentry_environment",
    "sharing_instance_visible_enabled",
    "sharing_member_lookup_enabled",
}

# Every field the SERVER_ONLY_FIELDS matrix rejects under MODE=local, minus
# database_url, which is covered separately since it also has a server-mode
# format check.
NEWLY_SERVER_ONLY = [
    "base_url",
    "cors_origins",
    "projects_root",
    "max_upload_size_mb",
    "run_sync_interval",
    "run_max_queue_age",
    "run_max_duration",
    "run_runtime",
    "agent_turn_timeout",
    "agent_exec_runtime",
    "agent_exec_timeout",
    "agent_exec_output_cap",
    "agent_exec_python",
]

NEWLY_SERVER_ONLY_VALUES: dict[str, object] = {
    "base_url": "http://example.com",
    "cors_origins": "http://example.com",
    "projects_root": "/tmp/projects",
    "max_upload_size_mb": 100,
    "run_sync_interval": 5.0,
    "run_max_queue_age": 3600,
    "run_max_duration": 86400,
    "run_runtime": "unsafe-process",
    "agent_turn_timeout": 60,
    "agent_exec_runtime": "unsafe-process",
    "agent_exec_timeout": 30,
    "agent_exec_output_cap": 1024,
    "agent_exec_python": "python3.13",
}


def test_server_only_fields_match_field_markers() -> None:
    """SERVER_ONLY_FIELDS is derived from per-field server_only markers."""
    assert SERVER_ONLY_FIELDS == EXPECTED_SERVER_ONLY
    marked = {
        name
        for name, field in Settings.model_fields.items()
        if isinstance(field.json_schema_extra, dict)
        and field.json_schema_extra.get("server_only")
    }
    assert marked == EXPECTED_SERVER_ONLY


def server_kwargs(**overrides: object) -> dict[str, object]:
    """A full, valid set of server-mode settings."""
    return {
        "mode": "server",
        "database_url": POSTGRES_URL,
        "redis_url": REDIS_URL,
        **overrides,
    }


def test_default_mode_is_local() -> None:
    s = Settings()
    assert s.mode == "local"
    assert s.is_local is True


def test_server_only_field_in_local_names_the_env_var_and_mode() -> None:
    with pytest.raises(ValueError, match=r"REDIS_URL.*MODE=local"):
        Settings(redis_url=REDIS_URL)


def test_explicit_postgres_database_url_in_local_is_rejected() -> None:
    """database_url is server-only now, so any explicit value is rejected in local."""
    with pytest.raises(ValueError, match=r"DATABASE_URL.*MODE=local"):
        Settings(database_url=POSTGRES_URL)


def test_full_valid_server_settings_construct() -> None:
    s = Settings(**server_kwargs())
    assert s.mode == "server"
    assert s.is_local is False


@pytest.mark.parametrize(
    ("drop", "match"),
    [
        ("database_url", "DATABASE_URL.*MODE=server"),
        ("redis_url", "REDIS_URL.*MODE=server"),
    ],
    ids=["no-postgres", "no-redis"],
)
def test_each_server_requirement_missing_fails(drop: str, match: str) -> None:
    kwargs = server_kwargs()
    del kwargs[drop]
    with pytest.raises(ValueError, match=match):
        Settings(**kwargs)


@pytest.mark.parametrize("field", NEWLY_SERVER_ONLY)
def test_newly_server_only_field_is_rejected_in_local(field: str) -> None:
    with pytest.raises(ValueError, match=f"{field.upper()}.*MODE=local"):
        Settings(**{field: NEWLY_SERVER_ONLY_VALUES[field]})


def test_database_url_is_rejected_in_local_even_when_sqlite() -> None:
    """database_url now lives in SERVER_ONLY_FIELDS, subsuming the old
    sqlite-only check."""
    with pytest.raises(ValueError, match=r"DATABASE_URL.*MODE=local"):
        Settings(database_url="sqlite:////tmp/explicit.db")


def test_run_lifecycle_caps_have_the_specified_defaults() -> None:
    s = Settings()
    assert s.run_max_queue_age == 1800
    assert s.run_max_duration == 259200


def test_database_url_still_required_postgres_in_server() -> None:
    with pytest.raises(ValueError, match="DATABASE_URL must be a postgresql URL"):
        Settings(**server_kwargs(database_url="sqlite:////tmp/x.db"))


def test_local_mode_with_only_data_dir_resolves_db_path_under_it(
    tmp_path: Path,
) -> None:
    s = Settings(data_dir=str(tmp_path))
    assert s.database_url == f"sqlite:///{s.data_dir_path}/pypsa-app.db"
    assert s.mode == "local"


def test_prefect_api_url_is_server_only() -> None:
    """Local mode runs ephemeral Prefect, which a configured API URL would bypass."""
    with pytest.raises(ValueError, match=r"PREFECT_API_URL.*MODE=local"):
        Settings(prefect_api_url="http://prefect-server:4200/api")

    s = Settings(**server_kwargs(prefect_api_url="http://prefect-server:4200/api"))
    assert s.prefect_api_url == "http://prefect-server:4200/api"


def test_auth_enabled_tracks_mode() -> None:
    assert Settings().auth_enabled is False
    assert Settings(**server_kwargs()).auth_enabled is True


def test_ratelimit_active_is_false_in_local() -> None:
    assert Settings().ratelimit_active is False
    assert Settings(**server_kwargs()).ratelimit_active is True


def test_local_mode_boots_with_default_workflow_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """default_workflow is a both-mode setting, not the server-only matrix."""
    monkeypatch.setenv("DEFAULT_WORKFLOW", "https://github.com/other/repo")
    s = Settings()
    assert s.mode == "local"
    assert s.default_workflow == "https://github.com/other/repo"


def test_default_workflow_ref_is_both_modes() -> None:
    """Not in the server-only matrix, so a later server_only marker is a
    deliberate change."""
    assert "default_workflow" not in SERVER_ONLY_FIELDS
    assert "default_workflow_ref" not in SERVER_ONLY_FIELDS


def test_default_workflow_ref_constructs_in_local_mode() -> None:
    s = Settings(default_workflow_ref="deadbeef")
    assert s.mode == "local"
    assert s.default_workflow_ref == "deadbeef"


def test_default_workflow_ref_constructs_in_server_mode() -> None:
    s = Settings(**server_kwargs(default_workflow_ref="deadbeef"))
    assert s.mode == "server"
    assert s.default_workflow_ref == "deadbeef"


def test_agent_exec_runtime_resolves_per_mode_and_explicit_wins() -> None:
    """agent_exec_runtime is server-only, so explicit overrides only apply
    in server mode; local mode always resolves to unsafe-process."""
    assert Settings().agent_exec_active is True
    assert Settings().resolved_agent_exec_runtime == "unsafe-process"
    assert Settings(**server_kwargs()).agent_exec_active is False
    assert Settings(**server_kwargs()).resolved_agent_exec_runtime == "disabled"
    assert (
        Settings(**server_kwargs(agent_exec_runtime="disabled")).agent_exec_active
        is False
    )
    assert (
        Settings(**server_kwargs(agent_exec_runtime="unsafe-process")).agent_exec_active
        is True
    )
    assert (
        Settings(**server_kwargs(agent_exec_runtime="microvm")).agent_exec_active
        is True
    )


def test_agent_exec_runtime_rejects_gvisor() -> None:
    with pytest.raises(ValidationError):
        Settings(**server_kwargs(agent_exec_runtime="gvisor"))


def test_agent_exec_runtime_is_server_only() -> None:
    assert "agent_exec_runtime" in SERVER_ONLY_FIELDS
    with pytest.raises(ValueError, match=r"AGENT_EXEC_RUNTIME.*MODE=local"):
        Settings(agent_exec_runtime="unsafe-process")


# --- construction once: vm, runs_enabled ----------------------------------


def _server(**overrides: object) -> Settings:
    return Settings(
        mode="server", database_url=POSTGRES_URL, redis_url=REDIS_URL, **overrides
    )


def test_vm_is_built_once_per_instance() -> None:
    from runner.settings import VmSettings

    a, b = Settings(), Settings()
    assert isinstance(a.vm, VmSettings)
    assert a.vm is a.vm
    assert a.vm is not b.vm


def test_relative_vm_cache_dir_still_fails_server_construction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VM_CACHE_DIR", "relative/dir")
    with pytest.raises(ValidationError):
        _server()


def test_runs_enabled_local_is_true() -> None:
    assert Settings(mode="local").runs_enabled is True


def test_runs_enabled_server_without_file_or_runtime_is_false(tmp_path: Path) -> None:
    s = _server(data_dir=str(tmp_path), run_runtime="disabled")
    assert s.runs_enabled is False


def test_runs_enabled_server_with_runtime_is_true(tmp_path: Path) -> None:
    s = _server(data_dir=str(tmp_path), run_runtime="unsafe-process")
    assert s.runs_enabled is True


def test_runs_enabled_server_with_backends_file_is_true(tmp_path: Path) -> None:
    (tmp_path / "backends.yaml").write_text("backends: []\n")
    assert _server(data_dir=str(tmp_path)).runs_enabled is True


def test_runs_enabled_is_fixed_at_construction(tmp_path: Path) -> None:
    s = _server(data_dir=str(tmp_path))
    assert s.runs_enabled is False
    (tmp_path / "backends.yaml").write_text("backends: []\n")
    assert s.runs_enabled is False


def test_capability_properties_local() -> None:
    s = Settings(mode="local")
    assert s.redis_enabled is False
    assert s.prefect_embedded is True
    assert s.backends_editable is True
    assert s.data_dir_confined is False
    assert s.agent_enabled is True


def test_capability_properties_server() -> None:
    s = _server()
    assert s.redis_enabled is True
    assert s.prefect_embedded is False
    assert s.backends_editable is False
    assert s.data_dir_confined is True
    assert s.agent_enabled is False


def test_resolved_agent_app_url_local_reads_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(LOCAL_APP_URL_ENV, "http://127.0.0.1:9")
    assert Settings(mode="local").resolved_agent_app_url == "http://127.0.0.1:9"
    monkeypatch.delenv(LOCAL_APP_URL_ENV)
    assert Settings(mode="local").resolved_agent_app_url is None


def test_resolved_agent_app_url_server_reads_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(LOCAL_APP_URL_ENV, "http://ignored")
    s = _server(agent_service_url="http://agent:8000", agent_app_url="http://api:8000")
    assert s.resolved_agent_app_url == "http://api:8000"
    assert _server().resolved_agent_app_url is None
