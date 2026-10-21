"""ask_jev(): the decision model over HTTP, every failure a JevError."""

import json
from typing import Any

import httpx
import pytest

from pypsa_app.backend.schemas.decision import (
    ChoiceAnswer,
    ChoiceQuestion,
    NoulQuestion,
)
from pypsa_app.backend.schemas.turn import ModelConfig
from pypsa_app.backend.services.agent.jev import JevError, ask_jev, jev_url

_CONFIG = ModelConfig(
    model="jev-1",
    api_key="sk-x",
    base_url="https://or.example/api/v1/",
    kind="decision",
)
_QUESTIONS = {
    "c0": ChoiceQuestion(
        type="choice", instructions="Sector?", options=["Power", "Heat"]
    ),
    "stale": NoulQuestion(type="noul", instructions="Stale?"),
}


def _client(handler: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _body(choice: str = "Heat") -> dict[str, Any]:
    return {
        "answers": {
            "c0": {
                "type": "choice",
                "choice": choice,
                "confidence": 0.9,
                "probabilities": {"Power": 0.1, "Heat": 0.9},
            },
            "stale": {"type": "noul", "noul": 0.2, "confidence": 0.7},
        },
        "usage": {"cost": 0.003},
    }


def test_url_sits_beside_the_chat_base() -> None:
    assert (
        jev_url("https://or.example/api/v1/")
        == "https://or.example/api/alpha/decisions"
    )
    assert jev_url("https://or.example/api") == "https://or.example/api/alpha/decisions"


async def test_sends_the_questions_and_parses_the_answers() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers["authorization"]
        return httpx.Response(200, json=_body())

    async with _client(handler) as http:
        response = await ask_jev(_CONFIG, "a state", _QUESTIONS, http=http)
    assert seen["auth"] == "Bearer sk-x"
    assert seen["body"]["questions"]["c0"] == {
        "type": "choice",
        "instructions": "Sector?",
        "criteria": ["Power", "Heat"],
    }
    assert response.cost == 0.003
    assert response.answers["c0"] == ChoiceAnswer(
        type="choice",
        choice="Heat",
        probabilities={"Power": 0.1, "Heat": 0.9},
        confidence=0.9,
    )


async def test_http_error_names_the_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="down")

    async with _client(handler) as http:
        with pytest.raises(JevError, match="could not be reached \\(HTTP 503\\)"):
            await ask_jev(_CONFIG, "s", _QUESTIONS, http=http)


async def test_http_error_carries_the_upstream_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="bad key")

    async with _client(handler) as http:
        with pytest.raises(JevError) as caught:
            await ask_jev(_CONFIG, "s", _QUESTIONS, http=http)
    assert caught.value.upstream_status == 401
    # The client-facing status stays the gateway's, whatever the endpoint said.
    assert caught.value.status_code == 502


async def test_unreachable_endpoint_names_the_error_class_not_the_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        msg = "no route"
        raise httpx.ConnectError(msg)

    async with _client(handler) as http:
        with pytest.raises(JevError) as caught:
            await ask_jev(_CONFIG, "s", _QUESTIONS, http=http)
    assert "ConnectError" in caught.value.detail
    assert "or.example" not in caught.value.detail
    assert caught.value.upstream_status is None


async def test_answer_outside_the_options_is_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_body(choice="Fuels"))

    async with _client(handler) as http:
        with pytest.raises(JevError, match="outside the questions"):
            await ask_jev(_CONFIG, "s", _QUESTIONS, http=http)


async def test_missing_answer_is_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"answers": {}, "usage": {}})

    async with _client(handler) as http:
        with pytest.raises(JevError, match="outside the questions"):
            await ask_jev(_CONFIG, "s", _QUESTIONS, http=http)
