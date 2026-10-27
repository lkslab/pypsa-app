"""decide() on a chat model and on the Decisions API, with no fallback between them."""

import logging
from typing import Any

import httpx
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pypsa_app.backend.agent.decide import (
    DecisionError,
    DecisionRequest,
    NoulAnswer,
    NoulQuestion,
    decide,
)
from pypsa_app.backend.schemas.turn import ModelConfig
from tests.helpers.agent_llm import patch_build_model, stub_decision_post

DECISION_URL = "https://decisions.example/v2/answer"


def _request(kind: str = "decision", api_key: str | None = "sk-x") -> DecisionRequest:
    return DecisionRequest(
        model=ModelConfig(
            model="jev-1", api_key=api_key, base_url=DECISION_URL, kind=kind
        ),
        state="The user asked about storage.",
        questions={
            "stale": NoulQuestion(type="noul", instructions="Is the title stale?"),
            "big": NoulQuestion(type="noul", instructions="Is it big?"),
        },
        subject_id="session-1",
    )


_DECISION_BODY: dict[str, Any] = {
    "id": "d1",
    "answers": {
        "stale": {"type": "noul", "noul": 0.7, "confidence": 0.8},
        "big": {"type": "noul", "noul": 0.1, "confidence": 0.5},
    },
    "usage": {"cost": 0.0012},
}


def _picks(answers: dict[str, str]) -> FunctionModel:
    """A model answering each question by a keyword of its prompt."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = str(messages[-1])
        pick = next(a for key, a in answers.items() if key in prompt)
        return ModelResponse(
            parts=[ToolCallPart(info.output_tools[0].name, {"answer": pick})]
        )

    return FunctionModel(respond)


async def test_chat_kind_runs_the_structured_decision_on_the_patched_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[ModelConfig] = []

    def fake_build(config: ModelConfig) -> FunctionModel:
        built.append(config)
        return _picks({"title": "yes", "big": "no"})

    patch_build_model(monkeypatch, fake_build)
    calls = stub_decision_post(monkeypatch, _DECISION_BODY)

    response = await decide(_request("chat"))

    assert [c.model for c in built] == ["jev-1"]
    assert calls["n"] == 0
    assert response.cost is None
    assert response.answers["stale"] == NoulAnswer(
        type="noul", p_yes=1.0, confidence=1.0
    )
    assert response.answers["big"] == NoulAnswer(type="noul", p_yes=0.0, confidence=1.0)


async def test_chat_kind_failure_raises_decision_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(messages: list[ModelMessage], info: AgentInfo) -> Any:
        msg = "model down"
        raise RuntimeError(msg)

    patch_build_model(monkeypatch, FunctionModel(boom))
    caplog.set_level(logging.WARNING)

    with pytest.raises(DecisionError) as exc:
        await decide(_request("chat"))

    assert str(exc.value)
    record = next(r for r in caplog.records if r.levelno == logging.WARNING)
    assert record.subject_id == "session-1"  # type: ignore[attr-defined]


async def test_decision_kind_posts_once_and_parses_answers_and_cost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = stub_decision_post(monkeypatch, _DECISION_BODY)

    response = await decide(_request())

    assert calls["n"] == 1
    assert calls["url"] == DECISION_URL
    assert calls["auth"] == "Bearer sk-x"
    assert calls["body"] == {
        "model": "jev-1",
        "state": "The user asked about storage.",
        "questions": {
            "stale": {"type": "noul", "instructions": "Is the title stale?"},
            "big": {"type": "noul", "instructions": "Is it big?"},
        },
    }
    assert response.cost == 0.0012
    assert response.answers["stale"] == NoulAnswer(
        type="noul", p_yes=0.7, confidence=0.8
    )
    assert response.answers["big"].p_yes == 0.1


async def test_decision_kind_parses_answers_when_usage_is_null(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_decision_post(monkeypatch, {**_DECISION_BODY, "usage": None})

    response = await decide(_request())

    assert response.cost is None
    assert response.answers["stale"].p_yes == 0.7


async def test_decision_kind_sends_no_authorization_header_without_a_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = stub_decision_post(monkeypatch, _DECISION_BODY)

    response = await decide(_request(api_key=None))

    assert calls["auth"] is None
    assert response.cost == 0.0012


@pytest.mark.parametrize(
    "stub",
    [
        {"payload": {"error": "boom"}, "status": 500},
        {"payload": {}, "error": httpx.InvalidURL("bad url")},
        {"payload": {"answers": {}, "usage": {}}},
        {"payload": {}, "raw_body": "<html>not json</html>"},
    ],
    ids=["http-500", "invalid-url", "unparseable-body", "not-json"],
)
async def test_decision_kind_failure_raises_after_one_request_with_no_fallback(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    stub: dict[str, Any],
) -> None:
    def no_model(config: ModelConfig) -> Any:
        msg = "no chat-model fallback"
        raise AssertionError(msg)

    patch_build_model(monkeypatch, no_model)
    calls = stub_decision_post(monkeypatch, **stub)
    caplog.set_level(logging.WARNING)

    with pytest.raises(DecisionError) as exc:
        await decide(_request())

    assert str(exc.value)
    assert calls["n"] == 1
    record = next(r for r in caplog.records if r.levelno == logging.WARNING)
    assert record.exc_info is not None
    assert record.subject_id == "session-1"  # type: ignore[attr-defined]
