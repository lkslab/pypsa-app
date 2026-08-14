"""Agent settings resolution."""

from pypsa_app.backend.settings import Settings


def test_agent_disabled_by_default() -> None:
    s = Settings()
    assert s.agent_enabled is False


def test_agent_enabled_requires_url_and_secret() -> None:
    assert Settings(agent_service_url="http://agent:8000").agent_enabled is False
    assert Settings(agent_service_secret="x").agent_enabled is False
    s = Settings(agent_service_url="http://agent:8000", agent_service_secret="x")
    assert s.agent_enabled is True
    assert s.agent_llm_provider == "anthropic"
    assert s.agent_turn_timeout == 600


def test_agent_app_url_falls_back_to_base_url() -> None:
    s = Settings(base_url="http://localhost:5173")
    assert s.agent_app_url is None
    assert (s.agent_app_url or s.base_url) == "http://localhost:5173"


def test_agent_app_url_overrides_base_url() -> None:
    s = Settings(base_url="http://localhost:5173", agent_app_url="http://api:8000")
    assert (s.agent_app_url or s.base_url) == "http://api:8000"
