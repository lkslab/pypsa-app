"""clean_title's normalization rules, generate_title's truncation seam, and
the POST /titles route."""

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

import agent.main as agent_main
from agent.title import (
    TITLE_INPUT_BUDGET,
    TitleRequest,
    accept_title,
    clean_title,
    generate_title,
    project_title_agent,
    title_agent,
)
from agent_contract.schemas import ModelConfig


def _model_config() -> ModelConfig:
    return ModelConfig(model="test-model", api_key="k", base_url="http://unused")


def test_strips_straight_quotes_and_trailing_period() -> None:
    assert clean_title('"Storage Capacity Comparison."') == (
        "Storage Capacity Comparison"
    )


def test_strips_curly_quotes_and_trailing_ellipsis() -> None:
    assert clean_title("“Grid Expansion Options…”") == "Grid Expansion Options"


def test_keeps_only_the_first_line() -> None:
    assert clean_title("Storage Duration Study\nfollowed by more text") == (
        "Storage Duration Study"
    )


def test_whitespace_only_output_returns_the_empty_string() -> None:
    assert clean_title("   \n\t  ") == ""


async def test_generate_title_cleans_the_model_output() -> None:
    request = TitleRequest(
        model=_model_config(),
        user_text="How much storage do we need?",
        assistant_text="It depends on the resolution.",
    )

    with title_agent.override(model=TestModel(custom_output_text='"Storage Needs."')):
        title = await generate_title(request)

    assert title == "Storage Needs"


async def test_generate_title_defaults_to_session_kind() -> None:
    request = TitleRequest(
        model=_model_config(),
        user_text="How much storage do we need?",
        assistant_text="It depends on the resolution.",
    )

    assert request.kind == "session"

    with (
        title_agent.override(model=TestModel(custom_output_text="Session Title")),
        project_title_agent.override(
            model=TestModel(custom_output_text="Project Title")
        ),
    ):
        title = await generate_title(request)

    assert title == "Session Title"


async def test_generate_title_project_kind_uses_the_project_agent() -> None:
    request = TitleRequest(
        model=_model_config(),
        user_text="How much storage do we need?",
        assistant_text="It depends on the resolution.",
        kind="project",
    )

    with (
        title_agent.override(model=TestModel(custom_output_text="Session Title")),
        project_title_agent.override(
            model=TestModel(custom_output_text='"Storage Study."')
        ),
    ):
        title = await generate_title(request)

    assert title == "Storage Study"


async def test_generate_title_rejects_an_echoed_reply() -> None:
    """A model that answers the exchange instead of naming it yields the
    empty string, which both name writers skip."""
    reply = (
        "I appreciate the ask, but I don't have the ability to write and run "
        "arbitrary Python scripts:"
    )
    request = TitleRequest(
        model=_model_config(),
        user_text="Can you write a short python test script and run it?",
        assistant_text=reply,
        kind="project",
    )
    with project_title_agent.override(model=TestModel(custom_output_text=reply)):
        assert await generate_title(request) == ""


async def test_generate_title_rejects_a_multi_line_reply() -> None:
    """A multi-line echo with a short opening line is rejected before
    clean_title can shrink it to that line."""
    reply = "Sure, I can help.\nHere's a Python script that prints a greeting."
    request = TitleRequest(
        model=_model_config(),
        user_text="Can you write a short python test script and run it?",
        assistant_text=reply,
        kind="project",
    )
    with project_title_agent.override(model=TestModel(custom_output_text=reply)):
        assert await generate_title(request) == ""


def test_accept_title_bounds() -> None:
    assert accept_title("one two three four five six seven eight") != ""
    assert accept_title("one two three four five six seven eight nine") == ""
    assert accept_title("x" * 61) == ""


async def test_long_inputs_are_truncated_before_reaching_the_model() -> None:
    captured: list[list[ModelMessage]] = []

    def capture(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        captured.append(messages)
        return ModelResponse(parts=[TextPart(content="Title")])

    request = TitleRequest(
        model=_model_config(),
        user_text="u" * (TITLE_INPUT_BUDGET + 500),
        assistant_text="a" * (TITLE_INPUT_BUDGET + 500),
    )

    with title_agent.override(model=FunctionModel(capture)):
        await generate_title(request)

    prompt = captured[0][-1].parts[-1].content
    assert "u" * TITLE_INPUT_BUDGET in prompt
    assert "u" * (TITLE_INPUT_BUDGET + 1) not in prompt
    assert "a" * TITLE_INPUT_BUDGET in prompt
    assert "a" * (TITLE_INPUT_BUDGET + 1) not in prompt


def _title_body() -> dict[str, object]:
    return {
        "model": _model_config().model_dump(),
        "user_text": "How much storage do we need?",
        "assistant_text": "It depends on the resolution.",
    }


def test_post_titles_returns_the_cleaned_title(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "disabled")
    model = TestModel(custom_output_text='"Grid Expansion Costs."')
    with (
        title_agent.override(model=model),
        TestClient(agent_main.create_app()) as client,
    ):
        response = client.post("/titles", json=_title_body())

    assert response.status_code == 200
    assert response.json() == {"title": "Grid Expansion Costs"}


def test_post_titles_missing_assistant_text_is_422(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "disabled")
    body = _title_body()
    del body["assistant_text"]
    with TestClient(agent_main.create_app()) as client:
        response = client.post("/titles", json=body)

    assert response.status_code == 422
