"""The scoper: a nested agent works the retrieval discipline and returns a brief.

`scoper_agent.override(model=FunctionModel(...))` scripts the retrieval
calls against the fixture knowledge tree; `run_scoper` wires the run to the
outer turn's model, usage and event queue. The model answers with a
`ScopingDecision` (ids and judgements); the brief's card text is copied
from the tool results by `assemble_brief`.
"""

import asyncio
from dataclasses import replace
from pathlib import Path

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

from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.knowledge_tools import family_grades
from pypsa_app.backend.agent.nested_agents import SUBAGENTS
from pypsa_app.backend.agent.scoper import (
    ScoperDeps,
    ScopingBrief,
    ScopingFailure,
    _dispatch_prompt,
    run_scoper,
    scoper_agent,
)
from pypsa_app.backend.schemas.agent import ToolCallPart as CallPart
from pypsa_app.backend.schemas.turn import KnowledgeConfig
from tests.helpers.agent import bare_deps, tool_calls

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


@pytest.fixture
def deps() -> TurnDeps:
    return bare_deps(
        knowledge=KnowledgeConfig(root=str(FIXTURE_ROOT)),
        events=asyncio.Queue(),
    )


def _last_part(messages, tool_name: str, part_type: type):
    for message in reversed(messages):
        for part in getattr(message, "parts", []):
            if isinstance(part, part_type) and part.tool_name == tool_name:
                return part
    return None


def _retries(messages) -> list[str]:
    """Every retry the output tool sent back, oldest first."""
    return [
        part.model_response()
        for message in messages
        for part in getattr(message, "parts", [])
        if isinstance(part, RetryPromptPart)
        and (part.tool_name or "").startswith("final_result")
    ]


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


# What the model answers with: ids and judgements only.
DECISION = {
    "topic_id": "alpha",
    "carriers": [{"id": "wind", "why": "The question is about wind build-out."}],
    "carriers_needed": False,
    "carrier_options": [],
    "method_ids": ["flat"],
    "flags": ["The grid is a European OSM extract, not the national topology."],
    "plain_summary": "The model builds onshore wind where land allows it.",
    "alternatives": ["beta"],
}

# The brief the consultant gets: DECISION joined to the fixture cards.
BRIEF = {
    "model": "pypsa-eur",
    "countries": ["DE"],
    "data_quality": {
        "families": {
            "demand-balances": "B",
            "power-fleet": "B",
            "grid": "C",
            "renewables-land": "A",
        },
        "flags": ["The grid is a European OSM extract, not the national topology."],
    },
    "topic": {
        "id": "alpha",
        "title": "Onshore wind expansion",
        "approach": (
            "Covered end to end. The model sites onshore wind from land "
            "eligibility and the wind carrier card's capacity density."
        ),
        "trade_offs": [
            "Siting detail costs nodes; a national total is fine at few nodes."
        ],
        "limitations": ["Land eligibility is a documented assumption, not data."],
        "questions": [
            {
                "key": "wind_siting",
                "question": "How should the model site onshore wind?",
                "kind": "single",
                "options": [
                    {
                        "value": "density",
                        "label": "From the carrier card's capacity density",
                        "detail": (
                            "the shipped siting, compared flat between the solved "
                            "networks"
                        ),
                        "default": True,
                        "methods": ["flat"],
                    },
                    {
                        "value": "national",
                        "label": "A national total, no siting",
                        "detail": "fewer nodes, no map",
                        "default": False,
                        "methods": [],
                    },
                ],
            }
        ],
        "version_anchor": "308c7397",
    },
    "carriers": [
        {
            "book": "generation_conversion",
            "id": "wind",
            "title": "Onshore and offshore wind generators",
            "summary": (
                "Where wind generators come from, which config keys size them, "
                "and how to read their capacity factors."
            ),
            "rungs": ["L1"],
            "executable": True,
            "why": "The question is about wind build-out.",
        }
    ],
    "carriers_needed": False,
    "carrier_options": [],
    "methods": [
        {
            "id": "flat",
            "family": "comparison",
            "what": (
                "Reads optimal capacity per carrier from two solved networks "
                "and reports the difference."
            ),
            "notes": "Needs both networks solved with the same carriers.",
        }
    ],
    "plain_summary": "The model builds onshore wind where land allows it.",
    "alternatives": ["beta"],
}


def _scripted(*responses):
    """A model that plays `responses` in order; each is a ModelResponse or a
    callable on (messages, info) making one. The last repeats."""

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        step = responses[min(model_fn.n, len(responses) - 1)]
        model_fn.n += 1
        return step(messages, info) if callable(step) else step

    model_fn.n = 0
    return model_fn


def _decide(data: dict = DECISION):
    return lambda messages, info: _final(info, "ScopingDecision", data)


def _calls(deps: TurnDeps) -> list[CallPart]:
    """The tool-call parts the nested run forwarded; the rest of its events
    (results, the delegation record) are run_nested's own, tested there."""
    assert deps.events is not None
    events = []
    while not deps.events.empty():
        events.append(deps.events.get_nowait())
    return tool_calls(events)


async def test_works_the_discipline_and_returns_the_brief(deps: TurnDeps) -> None:
    """Data quality, the list, one card, the carrier list, one carrier, the
    methods in one call, then the decision; every retrieval result reaches
    the model, every call reaches the queue, and the brief is the decision
    joined to the cards as the tools returned them."""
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
        return _final(info, "ScopingDecision", DECISION)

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
    assert outcome.model_dump() == BRIEF
    # The card text is the tool result's, not the model's: approach, trade-offs
    # and limitations from the topic card, what and notes from the method.
    assert outcome.topic.approach == seen["card"]["approach"]
    assert outcome.topic.trade_offs == seen["card"]["trade_offs"]
    assert outcome.topic.limitations == seen["card"]["limitations"]
    assert outcome.methods[0].notes == seen["methods"][0]["notes"]
    assert outcome.carriers[0].summary == seen["carrier"]["summary"]
    assert outcome.data_quality.families == family_grades(seen["quality"])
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
    calls = _calls(deps)
    assert [c.name for c in calls] == [
        "get_data_quality",
        "list_topics",
        "get_topic_card",
        "list_carriers",
        "get_carrier",
        "get_methods",
    ]
    assert all(c.agent == "scoper" and c.parent_id == "scope-1" for c in calls)
    # The nested reads keep the args the Context tab attributes documents by.
    assert calls[0].args == {}


async def test_a_decision_naming_unopened_cards_is_retried_with_the_known_ids(
    deps: TurnDeps,
) -> None:
    """A topic, carrier or method no tool returned goes back as a retry that
    names what was opened; the next decision that names only those passes."""
    retries: dict[str, list[str]] = {}

    def final(messages, info: AgentInfo) -> ModelResponse:
        retries["seen"] = _retries(messages)
        return _final(info, "ScopingDecision", DECISION)

    model_fn = _scripted(
        _call("get_topic_card", topic_id="alpha"),
        _decide(DECISION | {"topic_id": "gamma"}),
        _decide(DECISION | {"carriers": [{"id": "hydro"}]}),
        _call("get_carrier", carrier_id="wind"),
        _decide(DECISION | {"method_ids": ["flat"]}),
        _call("get_methods", method_ids=["flat"]),
        final,
    )

    with scoper_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_scoper(
            deps,
            question="wind?",
            countries=["DE"],
            model="pypsa-eur",
            usage=RunUsage(),
        )

    assert isinstance(outcome, ScopingBrief)
    topic, carrier, method = retries["seen"]
    assert "No topic card 'gamma' was opened" in topic
    assert "(opened: alpha)" in topic
    assert "No carrier card 'hydro' was opened" in carrier
    assert "(opened: none)" in carrier
    assert "No method 'flat' was fetched" in method
    assert "(fetched: none)" in method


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
        if calls["n"] == 4:
            return _call("get_methods", method_ids=["flat"])
        return _final(info, "ScopingDecision", DECISION | {"carriers": []})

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
    prompts: list[str] = []

    def first(messages, info: AgentInfo) -> ModelResponse:
        prompts.append(_prompt(messages))
        return _call("get_topic_card", topic_id="alpha")

    model_fn = _scripted(
        first,
        _call("get_carrier", carrier_id="wind"),
        _decide(DECISION | {"flags": [], "method_ids": []}),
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
    assert outcome.data_quality.flags == []
    assert outcome.carriers[0].rungs == ["L1"]
    assert prompts[0].endswith("Carriers: wind\nTopic: alpha (already scoped)")
    assert [c.name for c in _calls(deps)] == ["get_topic_card", "get_carrier"]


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


async def test_a_decision_that_never_names_an_opened_topic_is_a_failure(
    deps: TurnDeps,
) -> None:
    """A model that keeps answering without opening a card runs out of
    retries, and the dispatch comes back as a failure, never a brief."""
    with scoper_agent.override(model=FunctionModel(_scripted(_decide()))):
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
    assert spec.source == "src/pypsa_app/backend/agent/context/agents/scoper.md"
    assert "get_data_quality first" in spec.instructions
    assert "never a flag on its own" in spec.instructions
    assert "policy_relevant" not in spec.instructions
    assert "list_carriers" in spec.instructions
    assert "one get_methods" in spec.instructions
    assert "(already scoped) is a follow-up" in spec.instructions
    assert "(chosen)" in spec.instructions
    # The model names cards by id; the code copies their text into the brief.
    assert "verbatim" not in spec.instructions
    assert "Retype no card text" in spec.instructions
    assert "Return the card's id as topic_id" in spec.instructions
    assert "put their ids under method_ids" in spec.instructions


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
    model_fn = _scripted(
        _call("get_topic_card", topic_id="alpha"),
        _decide(
            DECISION
            | {
                "carriers": [],
                "carriers_needed": True,
                "carrier_options": ["Onshore and offshore wind generators"],
                "method_ids": [],
            }
        ),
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
    assert outcome.topic.approach.startswith("Covered end to end.")


async def test_named_carriers_reach_the_dispatch_prompt(deps: TurnDeps) -> None:
    prompts: list[str] = []

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        prompts.append(_prompt(messages))
        return _call("list_topics")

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
    assert "Carriers:" not in prompts[-1]


async def test_narrowed_sectors_reach_the_dispatch_prompt(deps: TurnDeps) -> None:
    prompts: list[str] = []

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        prompts.append(_prompt(messages))
        return _call("list_topics")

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
    """`all` goes into the prompt and the brief as the code normalises it,
    and the roll-up form of the data quality still yields a grade per family."""
    prompts: list[str] = []

    def first(messages, info: AgentInfo) -> ModelResponse:
        prompts.append(_prompt(messages))
        return _call("get_data_quality")

    model_fn = _scripted(
        first,
        _call("get_topic_card", topic_id="alpha"),
        _decide(DECISION | {"carriers": [], "method_ids": []}),
    )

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
    # DE grades the grid C and FR grades it differently; the worst wins.
    assert outcome.data_quality.families["grid"] == "C"
    assert set(outcome.data_quality.families) >= {"grid", "power-fleet"}


def test_family_grades_takes_the_worst_grade_in_either_form() -> None:
    per_country = {
        "countries": ["DE", "FR"],
        "cards": {
            "DE": {"name": "Germany", "families": {"grid": "C", "fleet": "A"}},
            "FR": {"name": "France", "families": {"grid": "B", "fleet": "D"}},
        },
    }
    roll_up = {
        "countries": ["DE", "FR", "ES", "IT", "PL", "NL"],
        "families": {
            "grid": {"worst": "C", "by_grade": {"C": ["DE"], "B": ["FR"]}},
            "fleet": {"worst": "D", "by_grade": {"D": ["FR"]}},
        },
    }

    assert family_grades(per_country) == {"grid": "C", "fleet": "D"}
    assert family_grades(roll_up) == {"grid": "C", "fleet": "D"}
    assert family_grades({"countries": [], "cards": {}}) == {}
