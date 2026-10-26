"""Build a PydanticAI model from the per-turn config.

Everything speaks the OpenAI chat completions protocol. OpenRouter (the default)
reaches every provider through one endpoint, Ollama and vLLM natively.
"""

import asyncio
import weakref

import httpx
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings

from pypsa_app.backend.schemas.turn import ModelConfig

# The read bound is the longest silence between streamed chunks: every request
# streams (`StreamingModel`), so a long answer is never cut off while it is
# still arriving.
LLM_REQUEST_TIMEOUT = httpx.Timeout(connect=10.0, read=180.0, write=30.0, pool=10.0)


class StreamingModel(WrapperModel):
    """The wrapped model with every request streamed.

    A nested agent (the scoper, the results analyst) and `Agent.run` ask for
    the response whole, which `OpenAIChatModel` serves as one unstreamed
    call: the read timeout then bounds the whole answer, and a brief that
    takes longer to generate dies at the bound and is resent, three times.
    Streamed, the bound times the silence between chunks, as it was written.
    """

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        async with self.wrapped.request_stream(
            messages, model_settings, model_request_parameters
        ) as stream:
            async for _ in stream:
                pass
        return stream.get()


# One client per event loop, so a gone loop never leaves a pooled connection behind.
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
    return StreamingModel(OpenAIChatModel(config.model, provider=provider))
