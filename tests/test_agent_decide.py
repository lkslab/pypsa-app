"""decide(): Jev's request/response shape and the emulation fallback."""

import json
import logging
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

import pypsa_app.backend.agent.decide as decide_module
from pypsa_app.backend.agent.decide import (
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionError,
    DecisionRequest,
    NoulAnswer,
    NoulQuestion,
    ScoreAnswer,
    ScoreQuestion,
    decide,
    decision_agent,
)
from pypsa_app.backend.schemas.turn import ModelConfig


def _config(kind: str = "decision") -> ModelConfig:
    return ModelConfig(
        model="jev-1", api_key="sk-x", base_url="https://or.example/api/v1/", kind=kind
    )


def _request(kind: str = "decision") -> DecisionRequest:
    return DecisionRequest(
        model=_config(kind),
        state="The user asked about storage.",
        questions={
            "stale": NoulQuestion(type="noul", instructions="Is the title stale?"),
            "topic": ChoiceQuestion(
                type="choice", instructions="Which topic?", options=["grid", "storage"]
            ),
            "size": ScoreQuestion(
                type="score",
                instructions="How big?",
                scale=["small", "medium", "large"],
            ),
        },
        subject_id="session-1",
    )


_JEV_BODY: dict[str, Any] = {
    "id": "d1",
    "model": "jev-1",
    "provider": "x",
    "answers": {
        "stale": {
            "type": "noul",
            "noul": 0.7,
            "confidence": 0.8,
            "probabilities": {},
            "legend": {},
        },
        "topic": {
            "type": "choice",
            "choice": "storage",
            "confidence": 0.9,
            "probabilities": {"grid": 0.1, "storage": 0.9},
            "legend": {},
        },
        "size": {
            "type": "score",
            "score": "medium",
            "confidence": 0.5,
            "probabilities": {"small": 0.2, "medium": 0.5, "large": 0.3},
            "legend": {},
        },
    },
    "usage": {"input_tokens": 10, "output_tokens": 5, "cost": 0.0012},
}


def _client(handler: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_jev_request_shape_and_answer_parsing() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=_JEV_BODY)

    async with _client(handler) as http:
        response = await decide(_request(), http=http)

    assert seen["url"] == "https://or.example/api/alpha/decisions"
    assert seen["auth"] == "Bearer sk-x"
    assert seen["body"] == {
        "model": "jev-1",
        "state": "The user asked about storage.",
        "questions": {
            "stale": {"type": "noul", "instructions": "Is the title stale?"},
            "topic": {
                "type": "choice",
                "instructions": "Which topic?",
                "criteria": {"grid": "grid", "storage": "storage"},
            },
            "size": {
                "type": "score",
                "instructions": "How big?",
                "criteria": ["small", "medium", "large"],
            },
        },
    }
    assert response.cost == 0.0012
    assert response.answers["stale"] == NoulAnswer(
        type="noul", p_yes=0.7, confidence=0.8
    )
    assert response.answers["topic"] == ChoiceAnswer(
        type="choice",
        choice="storage",
        probabilities={"grid": 0.1, "storage": 0.9},
        confidence=0.9,
    )
    assert isinstance(response.answers["size"], ScoreAnswer)
    assert response.answers["size"].position == "medium"


async def test_jev_failure_falls_back_to_emulation_and_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    caplog.set_level(logging.WARNING)
    async with _client(handler) as http:
        with decision_agent.override(model=TestModel()):
            response = await decide(_request(), http=http)

    assert set(response.answers) == {"stale", "topic", "size"}
    assert response.cost is None
    record = next(r for r in caplog.records if r.levelno == logging.WARNING)
    assert record.exc_info is not None
    assert record.subject_id == "session-1"  # type: ignore[attr-defined]


async def test_jev_failure_emulates_on_the_fallback_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[ModelConfig] = []

    def fake_build(config: ModelConfig) -> TestModel:
        built.append(config)
        return TestModel()

    monkeypatch.setattr(decide_module, "build_model", fake_build)
    fallback = ModelConfig(
        model="chat-1", api_key="sk-y", base_url="https://or.example/api/v1/"
    )
    request = _request().model_copy(update={"fallback": fallback})

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    async with _client(handler) as http:
        response = await decide(request, http=http)

    assert built == [fallback]
    assert set(response.answers) == {"stale", "topic", "size"}


def test_fallback_must_not_be_a_decision_model() -> None:
    with pytest.raises(ValidationError):
        DecisionRequest(
            model=_config("decision"),
            fallback=_config("decision"),
            state="s",
            questions={},
            subject_id="x",
        )


def test_duplicate_options_or_scale_are_rejected() -> None:
    with pytest.raises(ValidationError):
        ChoiceQuestion(type="choice", instructions="?", options=["a", "a"])
    with pytest.raises(ValidationError):
        ScoreQuestion(type="score", instructions="?", scale=["a", "b", "a"])


async def test_invalid_url_falls_back_with_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.InvalidURL("bad url")

    caplog.set_level(logging.WARNING)
    async with _client(handler) as http:
        with decision_agent.override(model=TestModel()):
            response = await decide(_request(), http=http)

    assert response.cost is None
    record = next(r for r in caplog.records if r.levelno == logging.WARNING)
    assert record.exc_info is not None
    assert record.subject_id == "session-1"  # type: ignore[attr-defined]


async def test_jev_unparseable_answer_falls_back() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"answers": {}, "usage": {}})

    async with _client(handler) as http:
        with decision_agent.override(model=TestModel()):
            response = await decide(_request(), http=http)

    assert response.cost is None
    assert set(response.answers) == {"stale", "topic", "size"}


def _batch_request() -> DecisionRequest:
    """One choice, two scores and one noul on a chat model: the batched path."""
    return DecisionRequest(
        model=_config("chat"),
        state="The user asked about storage.",
        questions={
            "topic": ChoiceQuestion(
                type="choice", instructions="Which topic?", options=["grid", "storage"]
            ),
            "size": ScoreQuestion(
                type="score",
                instructions="How big?",
                scale=["small", "medium", "large"],
            ),
            "fit": ScoreQuestion(
                type="score", instructions="How well?", scale=["poor", "fair", "good"]
            ),
            "stale": NoulQuestion(type="noul", instructions="Is the title stale?"),
        },
        subject_id="session-1",
    )


def _first_option(schema: dict[str, Any]) -> Any:
    """The first allowed value of one property's schema, True for a bool."""
    if schema.get("type") == "boolean":
        return True
    if "enum" in schema:
        return schema["enum"][0]
    return schema.get("const", "x")


def _answer_every_property(messages: list[ModelMessage], info: AgentInfo) -> Any:
    from pydantic_ai.messages import ModelResponse, ToolCallPart

    tool = info.output_tools[0]
    properties = tool.parameters_json_schema["properties"]
    args = {key: _first_option(schema) for key, schema in properties.items()}
    return ModelResponse(parts=[ToolCallPart(tool.name, args)])


async def test_emulation_answers_every_question_in_one_call() -> None:
    schemas: list[dict[str, Any]] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> Any:
        schemas.append(info.output_tools[0].parameters_json_schema)
        return _answer_every_property(messages, info)

    with decision_agent.override(model=FunctionModel(respond)):
        response = await decide(_batch_request())

    assert len(schemas) == 1
    properties = schemas[0]["properties"]
    assert set(properties) == {"topic", "size", "fit", "stale"}
    assert set(schemas[0]["required"]) == {"topic", "size", "fit", "stale"}
    assert properties["topic"]["enum"] == ["grid", "storage"]
    assert properties["size"]["enum"] == ["small", "medium", "large"]
    assert properties["fit"]["enum"] == ["poor", "fair", "good"]
    assert properties["stale"]["type"] == "boolean"
    assert properties["stale"]["description"] == "Is the title stale?"

    assert response.cost is None
    assert set(response.answers) == {"topic", "size", "fit", "stale"}
    assert response.answers["topic"] == ChoiceAnswer(
        type="choice",
        choice="grid",
        probabilities={"grid": 1.0, "storage": 0.0},
        confidence=1.0,
    )
    assert response.answers["size"] == ScoreAnswer(
        type="score",
        position="small",
        probabilities={"small": 1.0, "medium": 0.0, "large": 0.0},
        confidence=1.0,
    )
    assert response.answers["fit"] == ScoreAnswer(
        type="score",
        position="poor",
        probabilities={"poor": 1.0, "fair": 0.0, "good": 0.0},
        confidence=1.0,
    )
    assert response.answers["stale"] == NoulAnswer(
        type="noul", p_yes=1.0, confidence=1.0
    )


async def test_emulation_maps_a_no_to_p_yes_zero() -> None:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> Any:
        from pydantic_ai.messages import ModelResponse, ToolCallPart

        tool = info.output_tools[0]
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool.name,
                    {
                        "topic": "storage",
                        "size": "large",
                        "fit": "good",
                        "stale": False,
                    },
                )
            ]
        )

    with decision_agent.override(model=FunctionModel(respond)):
        response = await decide(_batch_request())

    assert response.answers["stale"] == NoulAnswer(
        type="noul", p_yes=0.0, confidence=1.0
    )
    assert response.answers["topic"] == ChoiceAnswer(
        type="choice",
        choice="storage",
        probabilities={"grid": 0.0, "storage": 1.0},
        confidence=1.0,
    )
    assert isinstance(response.answers["size"], ScoreAnswer)
    assert response.answers["size"].position == "large"


async def test_batched_emulation_failure_falls_back_to_one_call_per_question(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A batch the model cannot answer (here: it raises on any multi-field
    output) does not lose the response: every question is asked on its own."""
    calls: list[set[str]] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> Any:
        properties = info.output_tools[0].parameters_json_schema["properties"]
        calls.append(set(properties))
        if len(properties) > 1:
            msg = "too many fields"
            raise RuntimeError(msg)
        return _answer_every_property(messages, info)

    caplog.set_level(logging.WARNING)
    with decision_agent.override(model=FunctionModel(respond)):
        response = await decide(_batch_request())

    assert calls == [{"topic", "size", "fit", "stale"}] + [{"answer"}] * 4
    assert set(response.answers) == {"topic", "size", "fit", "stale"}
    assert response.answers["stale"] == NoulAnswer(
        type="noul", p_yes=1.0, confidence=1.0
    )
    assert response.answers["topic"] == ChoiceAnswer(
        type="choice",
        choice="grid",
        probabilities={"grid": 1.0, "storage": 0.0},
        confidence=1.0,
    )
    assert isinstance(response.answers["fit"], ScoreAnswer)
    assert response.answers["fit"].position == "poor"
    record = next(r for r in caplog.records if r.levelno == logging.WARNING)
    assert "batched" in record.getMessage()
    assert record.exc_info is not None
    assert record.subject_id == "session-1"  # type: ignore[attr-defined]


async def test_batched_output_off_the_schema_falls_back_per_question() -> None:
    """A batch answer that fails validation (an option off the list) is retried
    per question rather than failing the decision."""
    calls: list[set[str]] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> Any:
        from pydantic_ai.messages import ModelResponse, ToolCallPart

        tool = info.output_tools[0]
        properties = tool.parameters_json_schema["properties"]
        calls.append(set(properties))
        if len(properties) > 1:
            args = dict.fromkeys(properties, "nonsense")
            return ModelResponse(parts=[ToolCallPart(tool.name, args)])
        return _answer_every_property(messages, info)

    with decision_agent.override(model=FunctionModel(respond)):
        response = await decide(_batch_request())

    assert calls[0] == {"topic", "size", "fit", "stale"}
    assert calls[-4:] == [{"answer"}] * 4
    assert set(response.answers) == {"topic", "size", "fit", "stale"}


async def test_emulation_maps_each_question_type() -> None:
    with decision_agent.override(model=FunctionModel(_answer_every_property)):
        response = await decide(_request("chat"))

    assert response.cost is None
    stale = response.answers["stale"]
    assert isinstance(stale, NoulAnswer)
    assert stale.p_yes == 1.0
    assert stale.confidence == 1.0
    topic = response.answers["topic"]
    assert isinstance(topic, ChoiceAnswer)
    assert topic.choice == "grid"
    assert topic.probabilities == {"grid": 1.0, "storage": 0.0}
    size = response.answers["size"]
    assert isinstance(size, ScoreAnswer)
    assert size.position == "small"
    assert size.probabilities == {"small": 1.0, "medium": 0.0, "large": 0.0}


async def test_emulation_failure_raises_decision_error() -> None:
    def boom(messages: list[ModelMessage], info: AgentInfo) -> Any:
        msg = "model down"
        raise RuntimeError(msg)

    with decision_agent.override(model=FunctionModel(boom)):
        with pytest.raises(DecisionError) as exc:
            await decide(_request("chat"))

    assert str(exc.value)
