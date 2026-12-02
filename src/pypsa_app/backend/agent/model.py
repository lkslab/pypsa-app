"""Build a PydanticAI model from the per-turn config, over the OpenAI chat completions
protocol."""

import asyncio
import weakref

import httpx
from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from pypsa_app.backend.schemas.turn import ModelConfig
from pypsa_app.backend.services.metering.llm import MeteringTransport

# The read bound is the longest silence between streamed chunks.
LLM_REQUEST_TIMEOUT = httpx.Timeout(connect=10.0, read=180.0, write=30.0, pool=10.0)

# One client per event loop, so a gone loop never leaves a pooled connection behind.
_clients: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient] = (
    weakref.WeakKeyDictionary()
)


def _http_client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _clients.get(loop)
    if client is None:
        client = _clients[loop] = httpx.AsyncClient(
            timeout=LLM_REQUEST_TIMEOUT,
            transport=MeteringTransport(httpx.AsyncHTTPTransport()),
        )
    return client


def build_model(config: ModelConfig) -> Model:
    provider = OpenAIProvider(
        api_key=config.api_key or "unused",
        base_url=config.base_url,
        http_client=_http_client(),
    )
    return OpenAIChatModel(config.model, provider=provider)
