"""Agent settings resolution."""

from pathlib import Path

import pytest

from pypsa_app.backend.settings import Settings

# Agent env fields are server-mode only, so shapes that set them run in server
# mode with a full, valid server matrix.
POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://localhost:6379/0"


EXEC_HOST = {"exec_host_url": "http://exec-host:8000", "exec_host_secret": "s" * 16}


def server(**overrides: object) -> Settings:
    # A configured agent service needs the exec host it runs tool calls on.
    exec_host = EXEC_HOST if "agent_service_url" in overrides else {}
    return Settings(
        mode="server",
        database_url=POSTGRES_URL,
        redis_url=REDIS_URL,
        **(exec_host | overrides),
    )


def test_agent_enabled_by_default_in_local_mode() -> None:
    assert Settings().agent_enabled is True


def test_agent_enabled_requires_url_and_secret() -> None:
    assert (
        server(
            agent_service_url="http://agent:8000", agent_app_url="http://api:8000"
        ).agent_enabled
        is False
    )
    assert server(agent_service_secret="x").agent_enabled is False
    s = server(
        agent_service_url="http://agent:8000",
        agent_service_secret="x",
        agent_app_url="http://api:8000",
    )
    assert s.agent_enabled is True
    assert s.agent_llm_base_url == "https://openrouter.ai/api/v1"
    assert s.agent_turn_timeout == 600


def test_exec_host_required_when_agent_service_url_set() -> None:
    with pytest.raises(ValueError, match="EXEC_HOST_URL"):
        Settings(
            mode="server",
            database_url=POSTGRES_URL,
            redis_url=REDIS_URL,
            agent_service_url="http://agent:8000",
            agent_app_url="http://api:8000",
        )


def test_agent_app_url_required_when_agent_service_url_set() -> None:
    with pytest.raises(ValueError, match="AGENT_APP_URL is required"):
        server(agent_service_url="http://agent:8000")


def test_agent_app_url_with_agent_service_url_constructs() -> None:
    s = server(agent_service_url="http://agent:8000", agent_app_url="http://api:8000")
    assert s.agent_app_url == "http://api:8000"


def test_agent_app_url_unset_without_agent_service_url_is_fine() -> None:
    s = server()
    assert s.agent_app_url is None


def test_agent_app_url_local_mode_is_unaffected_by_the_server_rule() -> None:
    """The AGENT_APP_URL requirement is a server-mode rule. Local mode's own
    matrix already rejects agent_service_url regardless of agent_app_url."""
    with pytest.raises(ValueError, match=r"AGENT_SERVICE_URL.*MODE=local"):
        Settings(agent_service_url="http://agent:8000")


def test_knowledge_path_is_the_bundled_tree() -> None:
    import pypsa_app

    s = Settings(data_dir="/data")
    assert s.knowledge_path == Path(pypsa_app.__file__).parent / "knowledge"


def test_empty_agent_llm_api_key_env_falls_back_to_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_LLM_API_KEY", "")
    s = server(_env_file=None)
    assert s.agent_llm_api_key is None


def test_knowledge_path_defaults_to_the_bundled_tree() -> None:
    from pypsa_app.backend.settings import KNOWLEDGE_ROOT

    assert Settings().knowledge_path == KNOWLEDGE_ROOT


def test_knowledge_dir_wins_and_is_expanded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "x" / "topics").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))

    s = Settings(knowledge_dir="~/x")

    assert s.knowledge_path == (tmp_path / "x").resolve()


def test_knowledge_dir_is_not_a_server_only_setting(tmp_path: Path) -> None:
    (tmp_path / "topics").mkdir()

    s = Settings(mode="local", knowledge_dir=str(tmp_path))

    assert s.knowledge_path == tmp_path.resolve()


def test_knowledge_dir_without_topics_refuses_to_boot(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"KNOWLEDGE_DIR.*topics"):
        Settings(knowledge_dir=str(tmp_path))


# --- local agent secret minted at construction ------------------------------


def test_local_mode_mints_a_secret_that_is_not_explicit() -> None:
    s = Settings(mode="local")
    assert isinstance(s.agent_service_secret, str)
    assert s.agent_service_secret
    assert "agent_service_secret" not in s.model_fields_set


def test_two_local_instances_mint_different_secrets() -> None:
    assert (
        Settings(mode="local").agent_service_secret
        != Settings(mode="local").agent_service_secret
    )


def test_server_mode_without_a_secret_keeps_none() -> None:
    assert server().agent_service_secret is None


def test_create_app_and_settings_agree_on_the_secret() -> None:
    from pypsa_app.backend.main import create_app
    from pypsa_app.backend.settings import current, settings

    instance = Settings(mode="local")
    create_app(instance)
    assert current() is instance
    assert settings.agent_service_secret == instance.agent_service_secret
    assert instance.agent_service_secret


def test_resolve_app_url_503s_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    from pypsa_app.backend.services.agent.errors import AgentServiceError
    from pypsa_app.backend.services.agent.turn_spec import resolve_app_url
    from pypsa_app.backend.settings import LOCAL_APP_URL_ENV
    from tests.helpers.settings import settings_override

    monkeypatch.delenv(LOCAL_APP_URL_ENV, raising=False)
    settings_override(mode="local")
    with pytest.raises(AgentServiceError) as exc:
        resolve_app_url()
    assert exc.value.status_code == 503
    assert "AGENT_APP_URL" in str(exc.value)
