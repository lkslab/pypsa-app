"""Model construction from per-turn config."""

from agent_contract.schemas import ModelConfig
from pypsa_app.backend.agent.llm import build_model


def test_model_uses_base_url() -> None:
    config = ModelConfig(model="llama3", base_url="http://localhost:11434/v1")
    model = build_model(config)
    assert model.model_name == "llama3"


def test_missing_api_key_uses_placeholder() -> None:
    config = ModelConfig(
        model="claude-sonnet-4-5", base_url="https://api.anthropic.com/v1/"
    )
    model = build_model(config)
    assert "claude" in model.model_name
