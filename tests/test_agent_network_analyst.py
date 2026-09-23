"""The network analyst: reads a network by id through the app and has it drawn.

The analyst's model is scripted; the network listing, the figure route and the
specs back-channel are stubbed by respx. No exec config and no workdir: the
analyst must work for a network the user brought.
"""

import asyncio
import json
from http import HTTPStatus

import httpx
import pytest
import respx
from pydantic_ai.messages import (
    ModelResponse,
    RetryPromptPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RunUsage

from agent.artifact_tools import SPECS_HEADING
from agent.deps import TurnDeps
from agent.nested_agents import SUBAGENTS
from agent.network_analyst import (
    NETWORK_INSTRUCTIONS,
    NetworkBrief,
    NetworkFailure,
    network_agent,
    run_network_analyst,
)
from agent.schemas import ProjectDirInfo

PROJECT_ID = "11111111-1111-1111-1111-111111111111"
NETWORK_ID = "22222222-2222-2222-2222-222222222222"
BASE = "http://app:8000/api/v1/agent"
FIGURE_ID = "0123456789abcdef0123456789abcdef.json"
UNSOLVED_SET = ["conversion_graph", "capacity_bars", "capacity_map"]
SOLVED_SET = [*UNSOLVED_SET, "energy_flows", "dispatch"]


def _listing(*, solved: bool) -> list[dict]:
    return [
        {
            "id": NETWORK_ID,
            "name": "mine",
            "solved": solved,
            "source_run_id": None,
            "snapshots": {"count": 8760, "start": None, "end": None, "freq": "h"},
            "bus_carriers": ["AC"],
            "countries": ["DE"],
            "created_at": None,
            "record_missing": False,
        }
    ]


def _mock_listing(*, solved: bool) -> respx.Route:
    return respx.get(f"{BASE}/networks").mock(
        return_value=httpx.Response(200, json=_listing(solved=solved))
    )


def _mock_specs(status: int = HTTPStatus.OK) -> respx.Route:
    body = {"name": "specs.yaml", "content": "schema_version: '1'\nkeys: {}\n"}
    return respx.get(f"{BASE}/artifacts/specs.yaml").mock(
        return_value=httpx.Response(
            status, json=body if status == HTTPStatus.OK else {}
        )
    )


def _mock_figures(*, refuse: set[str] = frozenset()) -> respx.Route:
    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["kind"] in refuse:
            return httpx.Response(
                422, json={"detail": f"{body['kind']}: no bus has coordinates"}
            )
        return httpx.Response(
            201,
            json={
                "figure_id": FIGURE_ID,
                "name": body["name"],
                "caption": body["caption"],
                "media_type": "application/json",
                "kind": body["kind"],
                "summary": {"unit": "GW", "totals_gw": {"wind": 12.5}},
                "notes": [],
            },
        )

    return respx.post(f"{BASE}/networks/{NETWORK_ID}/figures").mock(side_effect=respond)


@pytest.fixture
async def deps():
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            project=ProjectDirInfo(
                project_id=PROJECT_ID, workdir=f"/nonexistent/projects/{PROJECT_ID}"
            ),
            events=asyncio.Queue(),
        )


def _last_part(messages, tool_name: str, part_type: type):
    for message in reversed(messages):
        for part in getattr(message, "parts", []):
            if isinstance(part, part_type) and part.tool_name == tool_name:
                return part
    return None


def _call(tool: str, **args: object) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(tool_name=tool, args=args)])


def _final(info: AgentInfo, kind: str, data: dict) -> ModelResponse:
    tool_name = next(t.name for t in info.output_tools if t.name.endswith(kind))
    return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=data)])


def _drain(deps: TurnDeps) -> list[tuple[str, dict]]:
    """The figure chips the analyst announced; the forwarded tool calls are
    `run_nested`'s business and left out."""
    assert deps.events is not None
    events = []
    while not deps.events.empty():
        event = deps.events.get_nowait()
        if event[0] == "figure":
            events.append(event)
    return events


def _sweep(kinds: list[str], *, gaps: list[str] | None = None):
    """A scripted analyst: get_network, one draw per kind, then the brief."""
    calls = {"n": 0}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_network")
        index = calls["n"] - 2
        if index < len(kinds):
            kind = kinds[index]
            return _call(
                "draw_network_figure",
                kind=kind,
                name=f"net-{kind}",
                caption=f"mine: {kind}",
                quantity="optimal" if "solved" in str(messages[1]) else "installed",
            )
        drawn = [_last_part(messages, "draw_network_figure", ToolReturnPart).content]
        info_part = _last_part(messages, "get_network", ToolReturnPart).content
        return _final(
            info,
            "NetworkBrief",
            {
                "network_id": NETWORK_ID,
                "name": info_part["name"],
                "solved": info_part["solved"],
                "figures": [
                    {
                        "anchor": f"net-{kind}",
                        "figure_id": FIGURE_ID,
                        "caption": f"mine: {kind}",
                    }
                    for kind in kinds
                ],
                "headline_numbers": drawn[0].get("summary", {})
                if isinstance(drawn[0], dict)
                else {},
                "draft_bullets": ["Wind leads with 12.5 GW."],
                "gaps": gaps or [],
                "plain_summary": "A small network.",
            },
        )

    return model_fn


@respx.mock
async def test_an_unsolved_network_gets_the_three_structural_charts(
    deps: TurnDeps,
) -> None:
    _mock_specs()
    _mock_listing(solved=False)
    figures = _mock_figures()

    with network_agent.override(model=FunctionModel(_sweep(UNSOLVED_SET))):
        brief = await run_network_analyst(deps, network_id=NETWORK_ID, usage=RunUsage())

    assert isinstance(brief, NetworkBrief)
    assert brief.solved is False
    assert [f.anchor for f in brief.figures] == [f"net-{k}" for k in UNSOLVED_SET]
    assert brief.headline_numbers == {"unit": "GW", "totals_gw": {"wind": 12.5}}
    posted = [json.loads(c.request.content)["kind"] for c in figures.calls]
    assert posted == UNSOLVED_SET
    events = _drain(deps)
    assert [e[0] for e in events] == ["figure"] * 3
    assert events[0][1]["figure_id"] == FIGURE_ID


@respx.mock
async def test_a_solved_network_gets_the_flows_and_the_dispatch_too(
    deps: TurnDeps,
) -> None:
    _mock_specs()
    _mock_listing(solved=True)
    figures = _mock_figures()

    with network_agent.override(model=FunctionModel(_sweep(SOLVED_SET))):
        brief = await run_network_analyst(deps, network_id=NETWORK_ID, usage=RunUsage())

    assert isinstance(brief, NetworkBrief)
    assert brief.solved is True
    assert len(brief.figures) == 5
    assert [json.loads(c.request.content)["kind"] for c in figures.calls] == SOLVED_SET
    assert len(_drain(deps)) == 5


@respx.mock
async def test_a_solved_only_kind_is_refused_locally_on_an_unsolved_network(
    deps: TurnDeps,
) -> None:
    _mock_specs()
    _mock_listing(solved=False)
    figures = _mock_figures()
    seen: dict[str, object] = {}
    calls = {"n": 0}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_network")
        if calls["n"] == 2:
            return _call(
                "draw_network_figure", kind="energy_flows", name="net-energy-flows"
            )
        seen["refusal"] = _last_part(
            messages, "draw_network_figure", ToolReturnPart
        ).content
        return _final(info, "NetworkFailure", {"error": "nothing drawn"})

    with network_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_network_analyst(
            deps, network_id=NETWORK_ID, usage=RunUsage()
        )

    assert isinstance(outcome, NetworkFailure)
    assert seen["refusal"] == {
        "error": "the network is not solved, so energy_flows does not apply"
    }
    assert not figures.calls


@respx.mock
async def test_a_draw_before_get_network_is_refused(deps: TurnDeps) -> None:
    _mock_specs()
    _mock_listing(solved=False)
    seen: dict[str, object] = {}
    calls = {"n": 0}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call(
                "draw_network_figure", kind="conversion_graph", name="net-structure"
            )
        seen["refusal"] = _last_part(
            messages, "draw_network_figure", ToolReturnPart
        ).content
        return _final(info, "NetworkFailure", {"error": "nothing drawn"})

    with network_agent.override(model=FunctionModel(model_fn)):
        await run_network_analyst(deps, network_id=NETWORK_ID, usage=RunUsage())

    assert seen["refusal"] == {"error": "Call get_network first."}


@respx.mock
async def test_a_refused_draw_is_retried_with_the_finding(deps: TurnDeps) -> None:
    _mock_specs()
    _mock_listing(solved=False)
    _mock_figures(refuse={"capacity_map"})
    seen: dict[str, object] = {}
    calls = {"n": 0}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_network")
        if calls["n"] == 2:
            return _call(
                "draw_network_figure", kind="capacity_map", name="net-capacity-map"
            )
        retry = _last_part(messages, "draw_network_figure", RetryPromptPart)
        seen["retry"] = retry.content if retry is not None else None
        return _final(
            info,
            "NetworkBrief",
            {
                "network_id": NETWORK_ID,
                "name": "mine",
                "solved": False,
                "gaps": ["capacity map: no bus has coordinates"],
                "plain_summary": "A small network without coordinates.",
            },
        )

    with network_agent.override(model=FunctionModel(model_fn)):
        brief = await run_network_analyst(deps, network_id=NETWORK_ID, usage=RunUsage())

    assert isinstance(brief, NetworkBrief)
    assert brief.gaps == ["capacity map: no bus has coordinates"]
    assert seen["retry"] == "capacity_map: no bus has coordinates"
    assert _drain(deps) == []


@respx.mock
async def test_an_unknown_network_is_reported(deps: TurnDeps) -> None:
    _mock_specs()
    _mock_listing(solved=False)
    seen: dict[str, object] = {}
    calls = {"n": 0}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_network")
        seen["info"] = _last_part(messages, "get_network", ToolReturnPart).content
        return _final(info, "NetworkFailure", {"error": "not in this project"})

    with network_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_network_analyst(deps, network_id="nope", usage=RunUsage())

    assert outcome == NetworkFailure(error="not in this project")
    assert seen["info"] == {"error": "network nope is not in this project"}


async def test_an_empty_network_id_fails_without_a_model(deps: TurnDeps) -> None:
    outcome = await run_network_analyst(deps, network_id="", usage=RunUsage())

    assert outcome == NetworkFailure(error="no network id given")


@respx.mock
async def test_the_request_and_the_specs_frame_the_analyst(deps: TurnDeps) -> None:
    _mock_specs()
    _mock_listing(solved=False)
    seen: dict[str, str] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        seen["prompt"] = messages[0].parts[-1].content
        return _final(info, "NetworkFailure", {"error": "stop"})

    with network_agent.override(model=FunctionModel(model_fn)):
        await run_network_analyst(
            deps, network_id=NETWORK_ID, request="the cost split", usage=RunUsage()
        )

    prompt = seen["prompt"]
    assert prompt.startswith(f"Network: {NETWORK_ID}\nRequest: the cost split")
    assert SPECS_HEADING in prompt
    assert "no keys settled yet" in prompt


@respx.mock
async def test_an_unreadable_specs_leaves_the_framing_out(deps: TurnDeps) -> None:
    _mock_specs(HTTPStatus.NOT_FOUND)
    seen: dict[str, str] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        seen["prompt"] = messages[0].parts[-1].content
        return _final(info, "NetworkFailure", {"error": "stop"})

    with network_agent.override(model=FunctionModel(model_fn)):
        await run_network_analyst(deps, network_id=NETWORK_ID, usage=RunUsage())

    assert "no specs readable" in seen["prompt"]


def test_the_analyst_is_registered_for_the_context_tab() -> None:
    spec = SUBAGENTS["network_analyst"]

    assert spec.agent is network_agent
    assert spec.instructions == NETWORK_INSTRUCTIONS
    assert spec.source == "src/agent/network_analyst.py"
    assert (
        list(SUBAGENTS).index("network_analyst")
        == list(SUBAGENTS).index("results_analyst") + 1
    )


def test_the_instructions_name_every_kind_and_anchor() -> None:
    for kind in [*SOLVED_SET, "cost_treemap", "cost_bars"]:
        assert kind in NETWORK_INSTRUCTIONS
    for anchor in [
        "net-structure",
        "net-capacity",
        "net-capacity-map",
        "net-energy-flows",
        "net-dispatch",
        "net-extra",
    ]:
        assert anchor in NETWORK_INSTRUCTIONS
