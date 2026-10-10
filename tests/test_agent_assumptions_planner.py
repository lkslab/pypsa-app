"""The assumptions planner: the study framing and the catalogue in one
prompt, a typed plan out, no tools, the default drawn on any failure."""

import asyncio
from pathlib import Path

import httpx
import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RunUsage

from agent.artifact_tools import SPECS_HEADING, settled_keys
from agent.assumptions_planner import (
    PLANNER_REQUEST_LIMIT,
    AssumptionsPlan,
    PlanFailure,
    planner_agent,
    render_catalogue,
    render_plan,
    run_assumptions_planner,
    trim_carrier,
)
from agent.deps import TurnDeps
from agent.nested_agents import SUBAGENTS
from agent_contract.schemas import KnowledgeConfig, ProjectDirInfo

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
PROJECT = ProjectDirInfo(
    project_id="11111111-1111-1111-1111-111111111111",
    workdir="/nonexistent",
    stage="scoping",
)
SPECS = """\
schema_version: "1"
keys:
  question: {value: "How much onshore wind by 2030?", why: user's words}
  model: {value: pypsa-eur, why: europe}
  topic_card: {value: alpha, why: the brief's pick}
  carriers: {value: [wind, nope], why: the technology at stake}
  sectors: {value: [electricity], why: power only}
  planning_horizons: {value: [2030], why: single year}
"""
CATALOGUE = [
    {
        "id": "onwind",
        "investment_unit": "EUR/kW",
        "provides": ["investment", "lifetime"],
        "side_products": [],
        "source": "DEA",
    },
    {
        "id": "CCGT",
        "investment_unit": "EUR/kW",
        "provides": ["investment", "efficiency"],
        "side_products": [],
        "source": "DEA",
    },
    {
        "id": "biomass-to-methanol",
        "investment_unit": "EUR/kW_MeOH",
        "provides": ["investment", "efficiency"],
        "side_products": ["heat"],
        "source": "DEA",
    },
]
DEFAULT_PLAN = {
    "technologies": ["onwind", "CCGT"],
    "groups": [{"label": "Power", "technologies": ["onwind", "CCGT"]}],
    "efficiency_kinds": {},
    "side_products": {},
    "plain_summary": "",
}
PLAN = {
    "technologies": ["onwind", "CCGT", "biomass-to-methanol"],
    "groups": [
        {"label": "Power", "technologies": ["onwind", "CCGT"]},
        {"label": "Fuels", "technologies": ["biomass-to-methanol"]},
    ],
    "efficiency_kinds": {},
    "side_products": {"biomass-to-methanol": ["heat"]},
    "plain_summary": "Adds the methanol plant the question turns on.",
    "rationale": "biomass-to-methanol: the topic card names it",
}


def _specs_transport(status: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/agent/artifacts/specs.yaml"
        assert request.headers["Authorization"] == "Bearer tok"
        if status != 200:
            return httpx.Response(status, json={"detail": "no session dir"})
        return httpx.Response(200, json={"name": "specs.yaml", "content": SPECS})

    return httpx.MockTransport(handler)


@pytest.fixture
async def deps():
    async with httpx.AsyncClient(transport=_specs_transport()) as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            project=PROJECT,
            knowledge=KnowledgeConfig(root=str(FIXTURE_ROOT)),
            events=asyncio.Queue(),
        )


def _prompt(messages) -> str:
    part = next(p for p in messages[0].parts if isinstance(p, UserPromptPart))
    assert isinstance(part.content, str)
    return part.content


def _final(info: AgentInfo, kind: str, data: dict) -> ModelResponse:
    tool_name = next(t.name for t in info.output_tools if t.name.endswith(kind))
    return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=data)])


def _events(deps: TurnDeps) -> list[tuple[str, dict]]:
    assert deps.events is not None
    out = []
    while not deps.events.empty():
        event = deps.events.get_nowait()
        # The delegation framing is run_nested's own, tested there.
        if not event[0].startswith("delegation-"):
            out.append(event)
    return out


async def _run(deps: TurnDeps) -> AssumptionsPlan | PlanFailure:
    return await run_assumptions_planner(
        deps,
        horizons=[2030],
        catalogue=CATALOGUE,
        default_plan=DEFAULT_PLAN,
        usage=RunUsage(),
        parent_id="assume-1",
    )


async def test_the_plan_comes_from_one_request_with_no_tool_call(
    deps: TurnDeps,
) -> None:
    seen: dict[str, str] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        seen["prompt"] = _prompt(messages)
        return _final(info, "AssumptionsPlan", PLAN)

    with planner_agent.override(model=FunctionModel(model_fn)):
        outcome = await _run(deps)

    assert isinstance(outcome, AssumptionsPlan)
    assert outcome.technologies == ["onwind", "CCGT", "biomass-to-methanol"]
    assert outcome.side_products == {"biomass-to-methanol": ["heat"]}
    assert outcome.rationale.startswith("biomass-to-methanol")
    assert _events(deps) == []
    prompt = seen["prompt"]
    assert prompt.startswith("Horizons: 2030\n")
    assert SPECS_HEADING in prompt
    assert "topic_card: alpha (the brief's pick)" in prompt
    # The topic card, trimmed to what a plan needs.
    assert "- id: alpha\n  title: Onshore wind expansion" in prompt
    assert "approach: Covered end to end." in prompt
    # The carrier card the specs names; the one it cannot find is skipped.
    assert "- id: wind\n  title: Onshore and offshore wind generators" in prompt
    assert "nope" not in prompt.split("Carrier cards:")[1].split("Default plan:")[0]
    assert (
        "Default plan:\ntechnologies: onwind, CCGT\ngroups: Power: onwind, CCGT"
        in prompt
    )
    assert "Catalogue (3 rows the cost data holds; use these ids only):" in prompt
    assert (
        "- biomass-to-methanol | EUR/kW_MeOH | provides: investment, efficiency "
        "| side products: heat | DEA"
    ) in prompt


async def test_without_a_project_the_prompt_says_no_specs_and_skips_cards() -> None:
    seen: dict[str, str] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        seen["prompt"] = _prompt(messages)
        return _final(info, "AssumptionsPlan", PLAN)

    async with httpx.AsyncClient() as http:
        deps = TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            knowledge=KnowledgeConfig(root=str(FIXTURE_ROOT)),
            events=asyncio.Queue(),
        )
        with planner_agent.override(model=FunctionModel(model_fn)):
            outcome = await _run(deps)

    assert isinstance(outcome, AssumptionsPlan)
    assert "no specs (no project in this session)" in seen["prompt"]
    assert "Topic card:\nnone named yet" in seen["prompt"]
    assert "Carrier cards:\nnone named yet" in seen["prompt"]


async def test_an_unreadable_specs_is_context_not_a_failure() -> None:
    seen: dict[str, str] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        seen["prompt"] = _prompt(messages)
        return _final(info, "AssumptionsPlan", PLAN)

    async with httpx.AsyncClient(transport=_specs_transport(404)) as http:
        deps = TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            project=PROJECT,
            knowledge=KnowledgeConfig(root=str(FIXTURE_ROOT)),
            events=asyncio.Queue(),
        )
        with planner_agent.override(model=FunctionModel(model_fn)):
            outcome = await _run(deps)

    assert isinstance(outcome, AssumptionsPlan)
    assert "no specs" in seen["prompt"]


async def test_the_request_cap_is_tight(deps: TurnDeps) -> None:
    assert PLANNER_REQUEST_LIMIT <= 2
    calls = {"n": 0}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        # An output the plan's shape refuses, every time: a retry per request.
        return _final(info, "AssumptionsPlan", {"technologies": "onwind"})

    with planner_agent.override(model=FunctionModel(model_fn)):
        outcome = await _run(deps)

    assert isinstance(outcome, PlanFailure)
    assert calls["n"] == PLANNER_REQUEST_LIMIT


async def test_a_failure_output_passes_through(deps: TurnDeps) -> None:
    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        return _final(info, "PlanFailure", {"error": "the catalogue is empty"})

    with planner_agent.override(model=FunctionModel(model_fn)):
        outcome = await _run(deps)

    assert outcome == PlanFailure(error="the catalogue is empty")


def test_trim_carrier_keeps_the_summary_and_caps_what_the_model_covers() -> None:
    card = {
        "id": "grid-scale-batteries",
        "title": "Grid-scale batteries",
        "summary": "Utility-scale batteries.",
        "when_to_use": ["add batteries", "known in pypsa-eur as: battery"],
        "models": [
            {"model": "pypsa-eur", "out_of_box": {"covers": "x" * 2000}},
            {"model": "pypsa-earth", "out_of_box": {"covers": "earth"}},
        ],
    }

    trimmed = trim_carrier(card, "pypsa-eur")

    assert trimmed["id"] == "grid-scale-batteries"
    assert trimmed["when_to_use"] == "add batteries known in pypsa-eur as: battery"
    assert trimmed["covers"].endswith("…")
    assert len(trimmed["covers"]) == 800
    assert trim_carrier(card, "pypsa-earth")["covers"] == "earth"
    assert trim_carrier({"id": "x", "title": "X"}, "pypsa-eur")["covers"] == ""


def test_rendering_the_catalogue_and_a_plan_is_one_line_per_thing() -> None:
    assert render_catalogue([]) == "(empty)"
    assert render_catalogue(CATALOGUE[:1]) == (
        "- onwind | EUR/kW | provides: investment, lifetime | side products: - | DEA"
    )
    assert render_plan({}) == (
        "technologies: -\ngroups: -\nefficiency kinds: -\nside products: -"
    )
    assert render_plan(PLAN).splitlines()[3] == (
        "side products: biomass-to-methanol: heat"
    )


def test_settled_keys_mirror_the_specs_values() -> None:
    keys = settled_keys(SPECS)

    assert keys["topic_card"] == "alpha"
    assert keys["carriers"] == ["wind", "nope"]
    assert settled_keys("not: [yaml") == {}
    assert settled_keys("keys: 3") == {}


def test_the_planner_is_registered_last_for_the_context_tab() -> None:
    spec = SUBAGENTS["assumptions_planner"]

    assert spec.agent is planner_agent
    assert spec.source == "src/agent/context/agents/assumptions_planner.md"
    assert "Refine the default plan" in spec.instructions
    assert "twelve at most" in spec.instructions
    assert list(SUBAGENTS)[-1] == "assumptions_planner"
