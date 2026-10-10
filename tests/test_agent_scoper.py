"""The scoper: a nested agent works the retrieval discipline and returns a brief.

`scoper_agent.override(model=FunctionModel(...))` scripts the retrieval
calls against the fixture knowledge tree; `run_scoper` wires the run to the
outer turn's model, usage and event queue.
"""

import asyncio
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from pydantic_ai.messages import (
    ModelResponse,
    RetryPromptPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RunUsage

from agent.deps import TurnDeps
from agent.nested_agents import SUBAGENTS
from agent.scoper import (
    ScoperDeps,
    ScopingBrief,
    ScopingFailure,
    _dispatch_prompt,
    run_scoper,
    scoper_agent,
)
from agent_contract.schemas import KnowledgeConfig

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


@pytest.fixture
async def deps():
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


def _prompt(messages) -> str:
    for message in messages:
        for part in getattr(message, "parts", []):
            if isinstance(part, UserPromptPart):
                return str(part.content)
    return ""


def _final(info: AgentInfo, kind: str, data: dict) -> ModelResponse:
    tool_name = next(t.name for t in info.output_tools if t.name.endswith(kind))
    return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=data)])


def _call(name: str, **args: object) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(tool_name=name, args=args)])


BRIEF = {
    "model": "pypsa-eur",
    "countries": ["DE"],
    "data_quality": {
        "families": {"grid": "C", "power-fleet": "B"},
        "flags": ["The grid is a European OSM extract, not the national topology."],
    },
    "topic": {
        "id": "alpha",
        "title": "Onshore wind expansion",
        "approach": "Covered end to end.",
        "trade_offs": [
            "Siting detail costs nodes; a national total is fine at few nodes."
        ],
        "limitations": ["Land eligibility is a documented assumption, not data."],
        "version_anchor": "308c7397",
    },
    "carriers": [
        {
            "book": "generation_conversion",
            "id": "wind",
            "title": "Onshore and offshore wind generators",
            "summary": "Where wind generators come from.",
            "rungs": ["L1"],
            "executable": True,
        }
    ],
    "carriers_needed": False,
    "carrier_options": [],
    "methods": [{"id": "flat", "family": "capacity", "what": "Sum capacity."}],
    "plain_summary": "The model builds onshore wind where land allows it.",
    "alternatives": ["beta"],
}


def _drain(deps: TurnDeps) -> list[tuple[str, dict]]:
    assert deps.events is not None
    events = []
    while not deps.events.empty():
        event = deps.events.get_nowait()
        # The delegation framing is run_nested's own, tested there.
        if not event[0].startswith("delegation-"):
            events.append(event)
    return events


async def test_works_the_discipline_and_returns_the_brief(deps: TurnDeps) -> None:
    """Data quality, the list, one card, the carrier list, one carrier, the
    methods in one call, then the brief; every retrieval result reaches the
    model, every call reaches the queue."""
    calls = {"n": 0}
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_data_quality")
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
            return _call("list_carriers")
        if calls["n"] == 5:
            seen["carriers"] = _last_part(
                messages, "list_carriers", ToolReturnPart
            ).content
            return _call("get_carrier", carrier_id="wind")
        if calls["n"] == 6:
            seen["carrier"] = _last_part(
                messages, "get_carrier", ToolReturnPart
            ).content
            return _call("get_methods", method_ids=["flat"])
        seen["methods"] = _last_part(messages, "get_methods", ToolReturnPart).content
        return _final(info, "ScopingBrief", BRIEF)

    with scoper_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_scoper(
            deps,
            question="How much onshore wind gets built in Germany?",
            countries=["de"],
            model="pypsa-eur",
            usage=RunUsage(),
            parent_id="scope-1",
        )

    assert isinstance(outcome, ScopingBrief)
    assert outcome.topic.trade_offs == [
        "Siting detail costs nodes; a national total is fine at few nodes."
    ]
    assert outcome.topic.limitations == [
        "Land eligibility is a documented assumption, not data."
    ]
    assert outcome.carriers[0].executable is True
    assert outcome.carriers_needed is False
    assert seen["quality"]["cards"]["DE"]["name"] == "Germany"
    assert [row["id"] for row in seen["topics"]] == ["alpha"]
    assert list(seen["card"])[:3] == ["approach", "trade_offs", "limitations"]
    assert "recipes" not in seen["card"]
    assert seen["carriers"]["demand"] == [
        {"id": "electricity-load", "title": "Electricity load"}
    ]
    assert seen["carrier"]["book"] == "generation_conversion"
    assert seen["carrier"]["section"]["boundary"][0]["rung"] == "L1"
    assert [m["id"] for m in seen["methods"]] == ["flat"]
    assert seen["methods"][0]["notes"].startswith("Needs both networks solved")
    events = _drain(deps)
    assert [(n, d["name"]) for n, d in events if n == "tool-call"] == [
        ("tool-call", "get_data_quality"),
        ("tool-call", "list_topics"),
        ("tool-call", "get_topic_card"),
        ("tool-call", "list_carriers"),
        ("tool-call", "get_carrier"),
        ("tool-call", "get_methods"),
    ]
    assert all(
        d["agent"] == "scoper" and d["parent_id"] == "scope-1" for _, d in events
    )
    # The nested reads keep the args the Context tab attributes documents by.
    first = events[0][1]
    assert first["args"] == {}


async def test_get_methods_reads_only_what_the_open_card_names(
    deps: TurnDeps,
) -> None:
    """Rule 5 is mechanical: a method the card does not name is refused with
    the card's own list, and nothing is read before a card is open."""
    calls = {"n": 0}
    retries: list[str] = []

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        retry = _last_part(messages, "get_methods", RetryPromptPart)
        if retry is not None:
            retries.append(str(retry.content))
        if calls["n"] == 1:
            return _call("get_methods", method_ids=["flat"])
        if calls["n"] == 2:
            return _call("get_topic_card", topic_id="alpha")
        if calls["n"] == 3:
            return _call("get_methods", method_ids=["flat", "patched"])
        return _final(info, "ScopingBrief", BRIEF)

    with scoper_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_scoper(
            deps,
            question="wind?",
            countries=["DE"],
            model="pypsa-eur",
            usage=RunUsage(),
        )

    assert isinstance(outcome, ScopingBrief)
    assert retries[0].startswith("No topic card is open")
    assert "does not name patched" in retries[-1]
    assert "it names flat" in retries[-1]


async def test_a_follow_up_dispatch_opens_the_card_and_the_carriers_only(
    deps: TurnDeps,
) -> None:
    """A follow-up dispatch with a topic id: the prompt marks the topic
    already scoped, the scoper opens that card and the carriers named, and
    the brief comes back without grades or methods."""
    calls = {"n": 0}
    prompts: list[str] = []

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        prompts.append(_prompt(messages))
        if calls["n"] == 1:
            return _call("get_topic_card", topic_id="alpha")
        if calls["n"] == 2:
            return _call("get_carrier", carrier_id="wind")
        return _final(
            info,
            "ScopingBrief",
            BRIEF | {"data_quality": {"families": {}, "flags": []}, "methods": []},
        )

    with scoper_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_scoper(
            deps,
            question="wind?",
            countries=["DE"],
            model="pypsa-eur",
            carriers=["wind"],
            topic_id=" alpha ",
            follow_up=True,
            usage=RunUsage(),
            parent_id="scope-2",
        )

    assert isinstance(outcome, ScopingBrief)
    assert outcome.methods == []
    assert outcome.data_quality.families == {}
    assert prompts[0].endswith("Carriers: wind\nTopic: alpha (already scoped)")
    events = _drain(deps)
    assert [(n, d["name"]) for n, d in events if n == "tool-call"] == [
        ("tool-call", "get_topic_card"),
        ("tool-call", "get_carrier"),
    ]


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
            countries=["DE"],
            model="pypsa-eur",
            usage=RunUsage(),
        )

    assert isinstance(outcome, ScopingFailure)
    assert outcome.nearest_topic == "beta"
    assert "pypsa-earth" in retry["text"]


async def test_a_run_that_never_produces_a_brief_is_a_failure(
    deps: TurnDeps,
) -> None:
    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        return _call("list_topics")

    with scoper_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_scoper(
            deps,
            question="anything",
            countries=["DE"],
            model="pypsa-eur",
            usage=RunUsage(),
        )

    assert isinstance(outcome, ScopingFailure)
    assert outcome.error


def test_the_scoper_is_registered_for_the_context_tab() -> None:
    spec = SUBAGENTS["scoper"]

    assert spec.agent is scoper_agent
    assert spec.source == "src/agent/context/agents/scoper.md"
    assert "get_data_quality first" in spec.instructions
    assert "never a flag on its own" in spec.instructions
    assert "policy_relevant" not in spec.instructions
    assert "list_carriers" in spec.instructions
    assert "one get_methods" in spec.instructions
    assert "(already scoped) is a follow-up" in spec.instructions
    assert "(chosen)" in spec.instructions


def test_a_chosen_topic_is_marked_chosen_and_a_follow_up_already_scoped() -> None:
    """A first dispatch naming the tile's topic runs the whole discipline
    from that card; only a follow-up gets the thin path."""
    first = ScoperDeps(
        turn=object(),  # type: ignore[arg-type]
        question="q",
        countries=["ES"],
        model="pypsa-eur",
        topic_id="clean-procurement",
    )
    later = replace(first, follow_up=True)

    assert _dispatch_prompt(first).endswith("Topic: clean-procurement (chosen)")
    assert _dispatch_prompt(later).endswith("Topic: clean-procurement (already scoped)")


async def test_a_brief_that_names_no_carrier_asks_for_one_and_still_scopes(
    deps: TurnDeps,
) -> None:
    """Executability is a per-carrier note, never a refusal: a brief with no
    carrier opened still scopes and flags the ask."""

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        return _final(
            info,
            "ScopingBrief",
            BRIEF
            | {
                "carriers": [],
                "carriers_needed": True,
                "carrier_options": ["Onshore and offshore wind generators"],
            },
        )

    with scoper_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_scoper(
            deps,
            question="How does Germany decarbonise?",
            countries=["DE"],
            model="pypsa-eur",
            usage=RunUsage(),
        )

    assert isinstance(outcome, ScopingBrief)
    assert outcome.carriers_needed is True
    assert outcome.carrier_options == ["Onshore and offshore wind generators"]
    assert outcome.topic.approach == "Covered end to end."


async def test_named_carriers_reach_the_dispatch_prompt(deps: TurnDeps) -> None:
    prompts: list[str] = []

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        prompts.append(_prompt(messages))
        return _final(info, "ScopingBrief", BRIEF)

    with scoper_agent.override(model=FunctionModel(model_fn)):
        await run_scoper(
            deps,
            question="wind and load",
            countries=["DE"],
            model="pypsa-eur",
            carriers=["wind", " load ", ""],
            usage=RunUsage(),
        )
        await run_scoper(
            deps,
            question="anything",
            countries=["DE"],
            model="pypsa-eur",
            usage=RunUsage(),
        )

    assert "Countries: DE\n" in prompts[0]
    assert "Sectors: all (every sector the model couples)" in prompts[0]
    assert "Carriers: wind, load" in prompts[0]
    assert "Carriers:" not in prompts[1]


async def test_narrowed_sectors_reach_the_dispatch_prompt(deps: TurnDeps) -> None:
    prompts: list[str] = []

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        prompts.append(_prompt(messages))
        return _final(info, "ScopingBrief", BRIEF)

    with scoper_agent.override(model=FunctionModel(model_fn)):
        await run_scoper(
            deps,
            question="heat?",
            countries=["DE"],
            model="pypsa-eur",
            sectors=["Heating", " transport"],
            usage=RunUsage(),
        )

    assert prompts[0].endswith("Sectors: heating, transport")


async def test_all_countries_reach_the_prompt_and_the_brief(deps: TurnDeps) -> None:
    prompts: list[str] = []

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        prompts.append(_prompt(messages))
        return _final(info, "ScopingBrief", BRIEF | {"countries": "all"})

    with scoper_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_scoper(
            deps,
            question="Cost-optimal expansion in Europe?",
            countries="ALL",
            model="pypsa-eur",
            usage=RunUsage(),
        )

    assert isinstance(outcome, ScopingBrief)
    assert outcome.countries == "all"
    assert "Countries: all (every country the model covers)" in prompts[0]
