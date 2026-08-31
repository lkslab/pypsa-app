"""MODE field and the local/server validity matrix."""

import pytest

from pypsa_app.backend.settings import Settings

POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://localhost:6379/0"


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
