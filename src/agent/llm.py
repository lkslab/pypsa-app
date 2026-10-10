"""Build a PydanticAI model from the per-turn config.

Everything speaks the OpenAI chat completions protocol. OpenRouter (the default)
reaches every provider through one endpoint, Ollama and vLLM natively.
"""

from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from agent_contract.schemas import ModelConfig


def build_model(config: ModelConfig) -> Model:
    provider = OpenAIProvider(
        api_key=config.api_key or "unused", base_url=config.base_url
    )
    return OpenAIChatModel(config.model, provider=provider)
