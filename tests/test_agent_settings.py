"""Agent settings resolution."""

from pathlib import Path

import pytest

from pypsa_app.backend.settings import Settings

# Agent env fields are server-mode only, so shapes that set them run in server
# mode with a full, valid server matrix.
POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://localhost:6379/0"


def server(**overrides: object) -> Settings:
    return Settings(
        mode="server",
        database_url=POSTGRES_URL,
        redis_url=REDIS_URL,
        **overrides,
    )


def test_agent_disabled_by_default() -> None:
    s = Settings()
    assert s.agent_enabled is False


def test_agent_enabled_requires_url_and_secret() -> None:
    assert server(agent_service_url="http://agent:8000").agent_enabled is False
    assert server(agent_service_secret="x").agent_enabled is False
    s = server(agent_service_url="http://agent:8000", agent_service_secret="x")
    assert s.agent_enabled is True
    assert s.agent_llm_base_url == "https://openrouter.ai/api/v1"
    assert s.agent_turn_timeout == 600


def test_agent_models_parse_with_first_as_default() -> None:
    s = server(agent_llm_models=" claude-sonnet-4-5, claude-haiku-4-5 ,,gpt-5.2 ")
    assert s.resolved_agent_models == [
        "claude-sonnet-4-5",
        "claude-haiku-4-5",
        "gpt-5.2",
    ]
    assert Settings().resolved_agent_models == ["z-ai/glm-5.3-flash"]


def test_agent_app_url_falls_back_to_base_url() -> None:
    s = server(base_url="http://localhost:5173")
    assert s.agent_app_url is None
    assert (s.agent_app_url or s.base_url) == "http://localhost:5173"


def test_agent_app_url_overrides_base_url() -> None:
    s = server(base_url="http://localhost:5173", agent_app_url="http://api:8000")
    assert (s.agent_app_url or s.base_url) == "http://api:8000"


def test_knowledge_path_is_the_bundled_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    import pypsa_app

    monkeypatch.delenv("KNOWLEDGE_DIR", raising=False)
    s = Settings(data_dir="/data", _env_file=None)
    assert s.knowledge_path == Path(pypsa_app.__file__).parent / "knowledge"


def test_knowledge_dir_overrides_the_bundled_tree(tmp_path: Path) -> None:
    s = Settings(data_dir="/data", knowledge_dir=str(tmp_path), _env_file=None)
    assert s.knowledge_path == tmp_path.resolve()


def test_empty_agent_llm_models_env_falls_back_to_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_LLM_MODELS", "")
    s = server(_env_file=None)
    assert s.resolved_agent_models == ["z-ai/glm-5.3-flash"]


def test_empty_agent_llm_api_key_env_falls_back_to_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_LLM_API_KEY", "")
    s = server(_env_file=None)
    assert s.agent_llm_api_key is None


def test_non_empty_agent_llm_models_env_still_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_LLM_MODELS", "a,b")
    s = server(_env_file=None)
    assert s.resolved_agent_models == ["a", "b"]
