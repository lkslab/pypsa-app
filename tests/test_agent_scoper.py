"""The scoper: a nested agent works the retrieval discipline and returns a brief.

`scoper_agent.override(model=FunctionModel(...))` scripts the retrieval
calls against the fixture knowledge tree; `run_scoper` wires the run to the
outer turn's model, usage and event queue.
"""

import asyncio
from pathlib import Path

import httpx
import pytest
from pydantic_ai.messages import (
    ModelResponse,
    RetryPromptPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RunUsage

from agent import knowledge_tools
from agent.deps import TurnDeps
from agent.schemas import KnowledgeConfig
from agent.scoper import ScopingBrief, ScopingFailure, run_scoper, scoper_agent
from agent.subagents import SUBAGENTS

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


@pytest.fixture
def ready(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    primed = {str(FIXTURE_ROOT)}
    monkeypatch.setattr(knowledge_tools, "_ready", primed)
    return primed


@pytest.fixture
async def deps(ready: set[str]):
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            knowledge=KnowledgeConfig(root=str(FIXTURE_ROOT)),
            events=asyncio.Queue(),
        )


def _last_part(messages, tool_name: str, part_type: type):
    for message in reversed(messages):
        for part in getattr(message, "parts", []):
            if isinstance(part, part_type) and part.tool_name == tool_name:
                return part
    return None


def _final(info: AgentInfo, kind: str, data: dict) -> ModelResponse:
    tool_name = next(t.name for t in info.output_tools if t.name.endswith(kind))
    return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=data)])


def _call(name: str, **args: object) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(tool_name=name, args=args)])


BRIEF = {
    "model": "pypsa-eur",
    "country": "DE",
    "data_quality": {
        "overall": "good",
        "scorecard": {"hydro": "fair"},
        "flags": ["Hydro inflow is a European aggregate, not national data."],
    },
    "topic": {
        "id": "alpha",
        "title": "Onshore wind expansion",
        "coverage": "ready",
        "approach": "Covered end to end.",
        "pitfalls": ["Land eligibility is a documented assumption, not data."],
        "version_anchor": "308c7397",
    },
    "recipes": [
        {
            "book": "generation_conversion",
            "id": "wind",
            "summary": "Where wind generators come from.",
            "rungs": ["L1"],
            "executable": True,
        }
    ],
    "methods": [{"id": "flat", "family": "capacity", "what": "Sum capacity."}],
    "policy_relevant": False,
    "policy_why": "A modelling question, no instrument at stake.",
    "can_scope": True,
    "plain_summary": "The model builds onshore wind where land allows it.",
    "alternatives": ["beta"],
}


def _drain(deps: TurnDeps) -> list[tuple[str, dict]]:
    assert deps.events is not None
    events = []
    while not deps.events.empty():
        events.append(deps.events.get_nowait())
    return events


async def test_works_the_discipline_and_returns_the_brief(deps: TurnDeps) -> None:
    """Data quality, the list, one card, one recipe, one method, then the brief;
    every retrieval result reaches the model, every call reaches the queue."""
    calls = {"n": 0}
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_data_quality", country="DE")
        if calls["n"] == 2:
            seen["quality"] = _last_part(
                messages, "get_data_quality", ToolReturnPart
            ).content
            return _call("list_topics")
        if calls["n"] == 3:
            seen["topics"] = _last_part(messages, "list_topics", ToolReturnPart).content
            return _call("get_topic_card", topic_id="alpha")
        if calls["n"] == 4:
            seen["card"] = _last_part(
                messages, "get_topic_card", ToolReturnPart
            ).content
            return _call("get_recipe", book="generation_conversion", recipe_id="wind")
        if calls["n"] == 5:
            seen["recipe"] = _last_part(messages, "get_recipe", ToolReturnPart).content
            return _call("get_method", method_id="flat")
        seen["method"] = _last_part(messages, "get_method", ToolReturnPart).content
        return _final(info, "ScopingBrief", BRIEF)

    with scoper_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_scoper(
            deps,
            question="How much onshore wind gets built in Germany?",
            country="de",
            model="pypsa-eur",
            usage=RunUsage(),
            parent_id="scope-1",
        )

    assert isinstance(outcome, ScopingBrief)
    assert outcome.topic.coverage == "ready"
    assert outcome.recipes[0].executable is True
    assert seen["quality"]["iso2"] == "DE"
    assert [row["id"] for row in seen["topics"]] == ["alpha"]
    assert seen["card"]["coverage"] == "ready"
    assert seen["recipe"]["section"]["boundary"][0]["rung"] == "L1"
    assert seen["method"]["id"] == "flat"
    events = _drain(deps)
    assert [(n, d["name"]) for n, d in events if n == "tool-call"] == [
        ("tool-call", "get_data_quality"),
        ("tool-call", "list_topics"),
        ("tool-call", "get_topic_card"),
        ("tool-call", "get_recipe"),
        ("tool-call", "get_method"),
    ]
    assert all(
        d["agent"] == "scoper" and d["parent_id"] == "scope-1" for _, d in events
    )
    # The nested reads keep the args the Context tab attributes documents by.
    first = events[0][1]
    assert first["args"] == {"country": "DE"}


async def test_a_card_without_a_section_for_the_model_retries_the_scoper(
    deps: TurnDeps,
) -> None:
    """beta has no pypsa-eur section: the retry names the models it covers, and
    the scoper answers with a failure naming the nearest topic."""
    calls = {"n": 0}
    retry: dict[str, str] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_topic_card", topic_id="beta")
        prompt = _last_part(messages, "get_topic_card", RetryPromptPart)
        retry["text"] = prompt.model_response()
        return _final(
            info,
            "ScopingFailure",
            {"error": "no eur card covers hydrogen pipelines", "nearest_topic": "beta"},
        )

    with scoper_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_scoper(
            deps,
            question="hydrogen pipelines",
            country="DE",
            model="pypsa-eur",
            usage=RunUsage(),
        )

    assert isinstance(outcome, ScopingFailure)
    assert outcome.nearest_topic == "beta"
    assert "pypsa-earth" in retry["text"]


async def test_a_gap_verdict_comes_back_as_a_brief_that_cannot_scope(
    deps: TurnDeps,
) -> None:
    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        return _final(
            info,
            "ScopingBrief",
            BRIEF
            | {
                "topic": BRIEF["topic"] | {"coverage": "gap"},
                "recipes": [],
                "can_scope": False,
                "plain_summary": "No executable method is wired for this yet.",
            },
        )

    with scoper_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_scoper(
            deps,
            question="storage",
            country="DE",
            model="pypsa-eur",
            usage=RunUsage(),
        )

    assert isinstance(outcome, ScopingBrief)
    assert outcome.can_scope is False
    assert outcome.topic.coverage == "gap"


async def test_a_run_that_never_produces_a_brief_is_a_failure(
    deps: TurnDeps,
) -> None:
    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        return _call("list_topics")

    with scoper_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_scoper(
            deps,
            question="anything",
            country="DE",
            model="pypsa-eur",
            usage=RunUsage(),
        )

    assert isinstance(outcome, ScopingFailure)
    assert outcome.error


def test_the_scoper_is_registered_for_the_context_tab() -> None:
    spec = SUBAGENTS["scoper"]

    assert spec.agent is scoper_agent
    assert spec.source == "src/agent/scoper.py"
    assert "get_data_quality first" in spec.instructions
