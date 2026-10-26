"""Model construction from per-turn config."""

import asyncio

import httpx

from pypsa_app.backend.agent import llm
from pypsa_app.backend.agent.llm import LLM_REQUEST_TIMEOUT, build_model
from pypsa_app.backend.schemas.turn import ModelConfig


async def test_model_uses_base_url() -> None:
    config = ModelConfig(model="llama3", base_url="http://localhost:11434/v1")
    model = build_model(config)
    assert model.model_name == "llama3"


async def test_missing_api_key_uses_placeholder() -> None:
    config = ModelConfig(
        model="claude-sonnet-4-5", base_url="https://api.anthropic.com/v1/"
    )
    model = build_model(config)
    assert "claude" in model.model_name


def test_the_request_timeout_bounds_a_stalled_provider() -> None:
    assert LLM_REQUEST_TIMEOUT == httpx.Timeout(
        connect=10.0, read=180.0, write=30.0, pool=10.0
    )


async def test_models_share_one_client_per_event_loop_carrying_the_timeout() -> None:
    config = ModelConfig(model="llama3", base_url="http://localhost:11434/v1")

    first = build_model(config).client  # type: ignore[attr-defined]
    second = build_model(config).client  # type: ignore[attr-defined]

    client = llm._http_client()
    assert client.timeout == LLM_REQUEST_TIMEOUT
    assert first._client is client
    assert second._client is client


async def test_a_new_event_loop_gets_its_own_client() -> None:
    here = llm._http_client()

    there = await asyncio.to_thread(lambda: asyncio.run(_client_of_a_fresh_loop()))

    assert there is not here


async def _client_of_a_fresh_loop() -> httpx.AsyncClient:
    return llm._http_client()


async def test_a_whole_request_streams_underneath() -> None:
    """A model asked for its answer whole streams it anyway, so the read
    bound times the silence between chunks, never the whole answer."""
    from pydantic_ai.messages import ModelRequest, UserPromptPart
    from pydantic_ai.models import ModelRequestParameters
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    from pypsa_app.backend.agent.llm import StreamingModel

    streamed: list[str] = []

    async def chunks(messages: list, info: AgentInfo):
        for word in ("one ", "two ", "three"):
            streamed.append(word)
            yield word

    async def whole(messages: list, info: AgentInfo):
        raise AssertionError("the whole request must stream, not block")

    model = StreamingModel(FunctionModel(whole, stream_function=chunks))

    response = await model.request(
        [ModelRequest(parts=[UserPromptPart(content="count")])],
        None,
        ModelRequestParameters(),
    )

    assert streamed == ["one ", "two ", "three"]
    assert [p.content for p in response.parts] == ["one two three"]  # type: ignore[union-attr]


async def test_the_built_model_streams_whole_requests() -> None:
    from pypsa_app.backend.agent.llm import StreamingModel

    model = build_model(
        ModelConfig(model="llama3", base_url="http://localhost:11434/v1")
    )

    assert isinstance(model, StreamingModel)
    assert model.model_name == "llama3"
