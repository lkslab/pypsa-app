"""MODE field and the local/server validity matrix."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from pypsa_app.backend.boot import check_server_infrastructure
from pypsa_app.backend.settings import (
    FIELD_SCOPES,
    SCOPES,
    Settings,
    out_of_scope_fields,
)
from tests.support.knowledge import FIXTURE_TREE
from tests.support.settings import BUCKET_SETTINGS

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
    "store_dir",
    "max_upload_size_mb",
    "run_sync_interval",
    "run_max_queue_age",
    "exec_runtime",
    "exec_host_url",
    "exec_host_secret",
    "callback_url_allowed_domains",
    "store_bucket_endpoint",
    "store_bucket_name",
    "store_bucket_access_key_id",
    "store_bucket_secret_access_key",
    "store_bucket_region",
    "store_presign_seconds",
    "store_part_size",
    "store_lazy_min_bytes",
    "store_exclude",
    "run_token_grace",
    "agent_subagent_models",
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
    "billing_enabled",
    "billing_default_monthly_credit",
}

# Fields rejected under MODE=local, minus database_url, which is tested separately.
NEWLY_SERVER_ONLY = [
    "base_url",
    "cors_origins",
    "projects_root",
    "store_dir",
    "max_upload_size_mb",
    "run_sync_interval",
    "run_max_queue_age",
    "exec_runtime",
    "exec_host_url",
    "exec_host_secret",
]

NEWLY_SERVER_ONLY_VALUES: dict[str, object] = {
    "base_url": "http://example.com",
    "cors_origins": "http://example.com",
    "projects_root": "/tmp/projects",
    "store_dir": "/tmp/store",
    "max_upload_size_mb": 100,
    "run_sync_interval": 5.0,
    "run_max_queue_age": 3600,
    "exec_runtime": "unsafe-process",
    "exec_host_url": "http://exec-host:8000",
    "exec_host_secret": "s" * 16,
}


def test_every_field_carries_a_valid_scope() -> None:
    for name, field in Settings.model_fields.items():
        assert isinstance(field.json_schema_extra, dict), name
        assert field.json_schema_extra.get("scope") in SCOPES, name
    assert set(FIELD_SCOPES) == set(Settings.model_fields)


def test_out_of_scope_fields_match_the_markers() -> None:
    assert out_of_scope_fields("local") == EXPECTED_SERVER_ONLY
    assert out_of_scope_fields("local") == {
        n for n, scope in FIELD_SCOPES.items() if scope == "server"
    }
    assert out_of_scope_fields("server") == {
        n for n, scope in FIELD_SCOPES.items() if scope == "local"
    }


def test_server_field_under_local_names_the_field_and_mode() -> None:
    with pytest.raises(
        ValueError, match=r"REDIS_URL is a server-mode setting.*MODE=local"
    ):
        Settings(redis_url=REDIS_URL)


def test_local_field_under_server_names_the_field_and_mode() -> None:
    with pytest.raises(
        ValueError, match=r"UPSTREAM_URL is a local-mode setting.*MODE=server"
    ):
        Settings(**server_kwargs(upstream_url="https://example.org"))


def server_kwargs(**overrides: object) -> dict[str, object]:
    """A full, valid set of server-mode settings."""
    return {
        "mode": "server",
        "database_url": POSTGRES_URL,
        "redis_url": REDIS_URL,
        **BUCKET_SETTINGS,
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
    settings = Settings(**kwargs)
    with pytest.raises(RuntimeError, match=match):
        check_server_infrastructure(settings)


@pytest.mark.parametrize("field", NEWLY_SERVER_ONLY)
def test_newly_server_only_field_is_rejected_in_local(field: str) -> None:
    with pytest.raises(ValueError, match=f"{field.upper()}.*MODE=local"):
        Settings(**{field: NEWLY_SERVER_ONLY_VALUES[field]})


def test_database_url_is_rejected_in_local_even_when_sqlite() -> None:
    """An explicit database_url is rejected under MODE=local."""
    with pytest.raises(ValueError, match=r"DATABASE_URL.*MODE=local"):
        Settings(database_url="sqlite:////tmp/explicit.db")


def test_run_lifecycle_caps_have_the_specified_defaults() -> None:
    s = Settings()
    assert s.run_max_queue_age == 1800
    assert s.run_max_duration == 259200


def test_database_url_still_required_postgres_in_server() -> None:
    settings = Settings(**server_kwargs(database_url="sqlite:////tmp/x.db"))
    with pytest.raises(RuntimeError, match="DATABASE_URL must be a postgresql URL"):
        check_server_infrastructure(settings)


def test_local_mode_with_only_data_dir_resolves_db_path_under_it(
    tmp_path: Path,
) -> None:
    s = Settings(data_dir=str(tmp_path))
    assert s.database_url == f"sqlite:///{s.data_dir_path}/pypsa-app.db"
    assert s.mode == "local"


def test_scratch_path_sits_under_data_dir(tmp_path: Path) -> None:
    s = Settings(data_dir=str(tmp_path))
    assert s.scratch_path == s.data_dir_path / "scratch"


def test_auth_enabled_tracks_mode() -> None:
    assert Settings().auth_enabled is False
    assert Settings(**server_kwargs()).auth_enabled is True


def test_ratelimit_active_is_false_in_local() -> None:
    assert Settings().ratelimit_active is False
    assert Settings(**server_kwargs()).ratelimit_active is True


def test_default_model_is_both_modes() -> None:
    """Not in the server-only matrix, so a later server_only marker is a
    deliberate change."""
    assert "default_model" not in out_of_scope_fields("local")


def test_default_model_constructs_in_both_modes() -> None:
    assert Settings().default_model == "pypsa-eur"
    assert Settings(**server_kwargs()).default_model == "pypsa-eur"


def test_default_model_takes_a_known_registry_id() -> None:
    assert Settings(knowledge_dir=str(FIXTURE_TREE), default_model="alpha")


def test_default_model_refuses_an_unknown_id_listing_the_known_ones() -> None:
    with pytest.raises(ValueError, match="nonsense") as exc_info:
        Settings(knowledge_dir=str(FIXTURE_TREE), default_model="nonsense")
    assert "alpha" in str(exc_info.value)


EXEC_HOST = {"exec_host_url": "http://exec-host:8000", "exec_host_secret": "s" * 16}


def test_exec_runtime_resolves_per_mode_and_explicit_wins() -> None:
    """Explicit `exec_runtime` applies in server mode only."""
    assert Settings().exec_active is True
    assert Settings().resolved_exec_runtime == "unsafe-process"
    assert Settings(**server_kwargs()).exec_active is False
    assert Settings(**server_kwargs()).resolved_exec_runtime == "disabled"
    assert (
        Settings(**server_kwargs(exec_runtime="disabled", **EXEC_HOST)).exec_active
        is False
    )
    assert (
        Settings(
            **server_kwargs(exec_runtime="unsafe-process", **EXEC_HOST)
        ).exec_active
        is True
    )
    assert (
        Settings(**server_kwargs(exec_runtime="microvm", **EXEC_HOST)).exec_active
        is True
    )


def test_exec_runtime_rejects_gvisor() -> None:
    with pytest.raises(ValidationError):
        Settings(**server_kwargs(exec_runtime="gvisor", **EXEC_HOST))


def test_exec_runtime_is_server_only() -> None:
    assert "exec_runtime" in out_of_scope_fields("local")
    with pytest.raises(ValueError, match=r"EXEC_RUNTIME.*MODE=local"):
        Settings(exec_runtime="unsafe-process")


# --- construction once: runs_enabled ----------------------------------


def _server(**overrides: object) -> Settings:
    return Settings(**server_kwargs(**overrides))


def test_runs_enabled_local_is_true() -> None:
    assert Settings(mode="local").runs_enabled is True


def test_runs_enabled_server_without_file_or_runtime_is_false(tmp_path: Path) -> None:
    s = _server(data_dir=str(tmp_path), exec_runtime="disabled")
    assert s.runs_enabled is False


def test_runs_enabled_server_with_runtime_is_true(tmp_path: Path) -> None:
    s = _server(data_dir=str(tmp_path), exec_runtime="unsafe-process", **EXEC_HOST)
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
    assert s.backends_editable is True
    assert s.data_dir_confined is False


def test_capability_properties_server() -> None:
    s = _server()
    assert s.redis_enabled is True
    assert s.backends_editable is False
    assert s.data_dir_confined is True


def test_the_agent_service_fields_are_gone() -> None:
    for name in (
        "agent_service_url",
        "agent_service_secret",
        "agent_app_url",
        "resolved_agent_app_url",
        "agent_enabled",
    ):
        assert name not in Settings.model_fields
        assert not hasattr(Settings, name)


def test_a_server_boots_without_any_agent_service_field() -> None:
    assert _server().mode == "server"


def test_worker_settings_are_both_modes() -> None:
    for name in ("worker_kinds", "worker_runs", "worker_tasks"):
        assert name not in out_of_scope_fields("local")
    s = Settings(worker_kinds="task", worker_runs=0, worker_tasks=3)
    assert s.mode == "local"
    assert s.worker_kind_set == {"task"}
    assert s.worker_caps == {"run": 0, "task": 3, "turn": 4}


BUCKET = {
    "store_bucket_endpoint": "http://garage:3900",
    "store_bucket_name": "pypsa",
    "store_bucket_access_key_id": "key",
    "store_bucket_secret_access_key": "secret",
}


def test_local_mode_without_a_bucket_boots() -> None:
    assert Settings(mode="local").store_bucket_enabled is False


def test_server_mode_without_a_bucket_raises() -> None:
    with pytest.raises(ValueError, match="STORE_BUCKET_ENDPOINT"):
        Settings(mode="server", database_url=POSTGRES_URL, redis_url=REDIS_URL)


def test_partial_bucket_settings_name_the_missing_ones() -> None:
    with pytest.raises(ValueError, match="STORE_BUCKET_NAME") as e:
        Settings(
            mode="server",
            database_url=POSTGRES_URL,
            redis_url=REDIS_URL,
            store_bucket_endpoint="http://garage:3900",
        )
    assert "STORE_BUCKET_SECRET_ACCESS_KEY" in str(e.value)
    assert "STORE_BUCKET_ENDPOINT" not in str(e.value).split("missing")[-1]


@pytest.mark.parametrize("field", sorted(BUCKET))
def test_bucket_settings_are_rejected_in_local_mode(field: str) -> None:
    with pytest.raises(ValueError, match="server-mode setting"):
        Settings(mode="local", **{field: BUCKET[field]})


@pytest.mark.parametrize(
    "url",
    [
        "https://hosted.example.org",
        "https://hosted.example.org:8443/x",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://[::1]:8000",
    ],
)
def test_upstream_url_accepts_https_or_loopback_http(url: str) -> None:
    assert Settings(mode="local", upstream_url=url).upstream_url == url


@pytest.mark.parametrize(
    "url",
    ["hosted.example", "http://hosted.lan:8000", "https://", "ftp://hosted.example"],
)
def test_upstream_url_rejects_a_url_the_plugin_would_misuse(url: str) -> None:
    with pytest.raises(ValueError, match="UPSTREAM_URL"):
        Settings(mode="local", upstream_url=url)


@pytest.mark.parametrize("mode", ["local", "server"])
def test_store_upstream_is_refused_through_kwargs(mode: str) -> None:
    kwargs = server_kwargs() if mode == "server" else {"mode": "local"}
    with pytest.raises(ValueError, match="STORE_UPSTREAM was renamed to UPSTREAM_URL"):
        Settings(**kwargs, store_upstream="https://hosted.example.org")


def test_store_upstream_is_refused_through_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STORE_UPSTREAM", "https://hosted.example.org")
    with pytest.raises(ValueError, match="STORE_UPSTREAM was renamed to UPSTREAM_URL"):
        Settings(mode="local")


def test_store_bucket_enabled_and_run_tokens_follow_server_mode() -> None:
    off = Settings(mode="local")
    on = Settings(**server_kwargs())
    assert (off.store_bucket_enabled, off.run_tokens_enabled) == (False, False)
    assert (on.store_bucket_enabled, on.run_tokens_enabled) == (True, True)


def test_store_host_per_mode() -> None:
    on = Settings(**server_kwargs(base_url="https://app.example.org:8443/sub"))
    assert on.store_host == "app.example.org:8443"
    local = Settings(mode="local", upstream_url="https://hosted.example.org/x")
    assert local.store_host == "hosted.example.org"
    assert Settings(mode="local").store_host == ""


def test_store_numeric_floors() -> None:
    with pytest.raises(ValueError, match="store_presign_seconds"):
        Settings(**server_kwargs(store_presign_seconds=59))
    with pytest.raises(ValueError, match="store_part_size"):
        Settings(**server_kwargs(store_part_size=0))
    with pytest.raises(ValueError, match="run_token_grace"):
        Settings(**server_kwargs(run_token_grace=-1))


LIMIT_DEFAULTS = {
    "local": {
        "agent_tool_call_budget": 60,
        "agent_exec_timeout": 600,
        "agent_turn_timeout": 1800,
        "agent_exec_output_cap": 262144,
    },
    "server": {
        "agent_tool_call_budget": 25,
        "agent_exec_timeout": 120,
        "agent_turn_timeout": 600,
        "agent_exec_output_cap": 32768,
    },
}


@pytest.mark.parametrize("mode", ["local", "server"])
def test_agent_limit_defaults_follow_the_mode(mode: str) -> None:
    kwargs = server_kwargs() if mode == "server" else {}
    built = Settings(**kwargs)
    for field, value in LIMIT_DEFAULTS[mode].items():
        assert getattr(built, field) == value, field
        assert field not in built.model_fields_set


def test_an_explicit_agent_limit_wins_over_the_local_default() -> None:
    built = Settings(agent_exec_timeout=30, agent_tool_call_budget=5)
    assert (built.agent_exec_timeout, built.agent_tool_call_budget) == (30, 5)
    assert built.agent_turn_timeout == 1800


def test_local_mode_accepts_the_llm_key_and_base_url() -> None:
    built = Settings(
        agent_llm_api_key="sk-local", agent_llm_base_url="http://localhost:11434/v1"
    )
    assert built.agent_llm_api_key == "sk-local"
    assert built.agent_llm_base_url == "http://localhost:11434/v1"


def test_tool_call_budget_has_a_floor() -> None:
    with pytest.raises(ValidationError):
        Settings(agent_tool_call_budget=0)
