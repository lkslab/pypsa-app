"""MODE field and the local/server validity matrix."""

import pytest

from pypsa_app.backend.settings import SERVER_ONLY_FIELDS, Settings

POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://localhost:6379/0"

EXPECTED_SERVER_ONLY = {
    "demo_mode",
    "auth_registration_enabled",
    "session_ttl",
    "snakedispatch_backends",
    "callback_url_allowed_domains",
    "prefect_api_url",
    "agent_service_url",
    "agent_service_secret",
    "agent_app_url",
    "agent_llm_models",
    "agent_llm_api_key",
    "agent_llm_base_url",
    "redis_url",
    "plot_cache_ttl",
    "network_cache_ttl",
    "max_cache_size_mb",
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
    with pytest.raises(ValueError, match="REDIS_URL.*MODE=local"):
        Settings(redis_url=REDIS_URL)


def test_explicit_postgres_database_url_in_local_is_rejected() -> None:
    with pytest.raises(ValueError, match="MODE=local requires SQLite"):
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


def test_prefect_api_url_is_server_only() -> None:
    """Local mode runs ephemeral Prefect, which a configured API URL would bypass."""
    with pytest.raises(ValueError, match="PREFECT_API_URL.*MODE=local"):
        Settings(prefect_api_url="http://prefect-server:4200/api")

    s = Settings(**server_kwargs(prefect_api_url="http://prefect-server:4200/api"))
    assert s.prefect_api_url == "http://prefect-server:4200/api"


def test_auth_enabled_tracks_mode() -> None:
    assert Settings().auth_enabled is False
    assert Settings(**server_kwargs()).auth_enabled is True


def test_ratelimit_active_is_false_in_local() -> None:
    assert Settings().ratelimit_active is False
    assert Settings(**server_kwargs()).ratelimit_active is True


def test_agent_exec_active_defaults_by_mode_and_explicit_wins() -> None:
    assert Settings().agent_exec_active is True
    assert Settings(**server_kwargs()).agent_exec_active is False
    assert Settings(agent_exec_enabled=False).agent_exec_active is False
    assert Settings(**server_kwargs(agent_exec_enabled=True)).agent_exec_active is True
