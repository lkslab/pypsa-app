"""Build a PydanticAI model from the per-turn config."""

from pydantic_ai.models import Model
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.openai import OpenAIProvider

from agent.schemas import ModelConfig


def build_model(config: ModelConfig) -> Model:
    if config.provider == "anthropic":
        return AnthropicModel(
            config.model, provider=AnthropicProvider(api_key=config.api_key)
        )
    # openai and openai_compatible differ only in base_url.
    provider = OpenAIProvider(
        api_key=config.api_key or "unused", base_url=config.base_url
    )
    return OpenAIChatModel(config.model, provider=provider)
