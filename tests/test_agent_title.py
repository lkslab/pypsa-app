"""clean_title's normalization rules, generate_title's truncation seam, and
title_turn's plans."""

import logging

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

import pypsa_app.backend.agent.title as title_module
from pypsa_app.backend.agent.decide import DecisionRequest, DecisionResponse, NoulAnswer
from pypsa_app.backend.agent.title import (
    TITLE_INPUT_BUDGET,
    TitleRequest,
    accept_title,
    clean_title,
    generate_title,
    project_title_agent,
    title_agent,
    title_turn,
)
from pypsa_app.backend.schemas.turn import ModelConfig, TitlePlan
from pypsa_app.backend.services.agent.turn_sink import TitleProposed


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


def _roles() -> dict[str, ModelConfig]:
    return {"chat": _model_config()}


def _failing_model() -> FunctionModel:
    def boom(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        msg = "model down"
        raise RuntimeError(msg)

    return FunctionModel(boom)


async def test_title_turn_first_names_the_session() -> None:
    plan = TitlePlan(kind="first", user_text="How much storage do we need?")
    with (
        title_agent.override(model=TestModel(custom_output_text='"Storage Needs."')),
        project_title_agent.override(model=_failing_model()),
    ):
        proposals = await title_turn(plan, _roles(), "It depends.")

    assert proposals == TitleProposed("Storage Needs", None)


async def test_title_turn_first_names_both_from_the_prompt_alone() -> None:
    """At turn start the reply does not exist yet: an empty assistant text
    still names the session and the project."""
    plan = TitlePlan(kind="first", user_text="Storage?", name_project=True)
    with (
        title_agent.override(model=TestModel(custom_output_text="Storage Needs")),
        project_title_agent.override(
            model=TestModel(custom_output_text="Storage Study")
        ),
    ):
        proposals = await title_turn(plan, _roles(), "")

    assert proposals == TitleProposed("Storage Needs", "Storage Study")


async def test_title_turn_first_with_project_names_both() -> None:
    plan = TitlePlan(kind="first", user_text="Storage?", name_project=True)
    with (
        title_agent.override(model=TestModel(custom_output_text="Storage Needs")),
        project_title_agent.override(
            model=TestModel(custom_output_text="Storage Study")
        ),
    ):
        proposals = await title_turn(plan, _roles(), "It depends.")

    assert proposals == TitleProposed("Storage Needs", "Storage Study")


@pytest.mark.parametrize(
    ("p_yes", "retitled"), [(0.9, False), (0.95, True)], ids=["at-threshold", "above"]
)
async def test_title_turn_drift_retitles_only_above_the_threshold(
    monkeypatch: pytest.MonkeyPatch, *, p_yes: float, retitled: bool
) -> None:
    seen: list[DecisionRequest] = []

    async def fake_decide(request: DecisionRequest) -> DecisionResponse:
        seen.append(request)
        return DecisionResponse(
            answers={"drifted": NoulAnswer(type="noul", p_yes=p_yes, confidence=1.0)}
        )

    monkeypatch.setattr(title_module, "decide", fake_decide)
    plan = TitlePlan(
        kind="drift", user_text="Now wind?", state="Title: Solar\nuser: hi"
    )
    with title_agent.override(model=TestModel(custom_output_text="Wind Study")):
        proposals = await title_turn(plan, _roles(), "x" * 3000)

    assert (proposals is not None) is retitled
    if proposals is not None:
        assert proposals == TitleProposed("Wind Study", None)
    (request,) = seen
    assert request.state.startswith("Title: Solar\nuser: hi\nassistant: xxx")
    assert request.state.endswith("x" * 1500)
    assert "x" * 1501 not in request.state


async def test_title_turn_failure_returns_none_and_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    plan = TitlePlan(kind="first", user_text="Storage?")
    with (
        title_agent.override(model=_failing_model()),
        caplog.at_level(logging.WARNING, logger="pypsa_app.backend.agent.title"),
    ):
        proposals = await title_turn(plan, _roles(), "x", session_id="sess-1")

    assert proposals is None
    (record,) = [r for r in caplog.records if r.name == "pypsa_app.backend.agent.title"]
    assert record.session_id == "sess-1"


async def test_title_turn_keeps_the_session_title_when_only_the_project_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    plan = TitlePlan(kind="first", user_text="Storage?", name_project=True)
    with (
        title_agent.override(model=TestModel(custom_output_text="Storage Needs")),
        project_title_agent.override(model=_failing_model()),
        caplog.at_level(logging.WARNING, logger="pypsa_app.backend.agent.title"),
    ):
        proposals = await title_turn(plan, _roles(), "It depends.", session_id="s1")

    assert proposals == TitleProposed("Storage Needs", None)
    assert [
        r.session_id
        for r in caplog.records
        if r.name == "pypsa_app.backend.agent.title"
    ] == ["s1"]
