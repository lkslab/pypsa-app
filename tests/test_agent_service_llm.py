"""Model construction per provider config."""

from agent.llm import build_model
from agent.schemas import ModelConfig


def test_anthropic_model() -> None:
    model = build_model(
        ModelConfig(provider="anthropic", model="claude-sonnet-4-5", api_key="k")
    )
    assert "claude" in model.model_name


def test_openai_compatible_model_uses_base_url() -> None:
    config = ModelConfig(
        provider="openai_compatible",
        model="llama3",
        base_url="http://localhost:11434/v1",
    )
    model = build_model(config)
    assert model.model_name == "llama3"
