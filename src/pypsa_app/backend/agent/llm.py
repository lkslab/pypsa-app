"""Build a PydanticAI model from the per-turn config.

Everything speaks the OpenAI chat completions protocol. OpenRouter (the default)
reaches every provider through one endpoint, Ollama and vLLM natively.
"""

import asyncio
import weakref

import httpx
from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from pypsa_app.backend.schemas.turn import ModelConfig

# A stalled provider fails the call instead of holding a worker slot: the read
# bound is the longest silence between streamed chunks.
LLM_REQUEST_TIMEOUT = httpx.Timeout(connect=10.0, read=180.0, write=30.0, pool=10.0)

# One client per event loop, so a turn's calls share a connection pool and a
# loop that is gone never leaves a pooled connection behind for the next.
_clients: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient] = (
    weakref.WeakKeyDictionary()
)


def _http_client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _clients.get(loop)
    if client is None:
        client = _clients[loop] = httpx.AsyncClient(timeout=LLM_REQUEST_TIMEOUT)
    return client


def build_model(config: ModelConfig) -> Model:
    provider = OpenAIProvider(
        api_key=config.api_key or "unused",
        base_url=config.base_url,
        http_client=_http_client(),
    )
    return OpenAIChatModel(config.model, provider=provider)
