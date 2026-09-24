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
FIGURE_ID = "0123456789abcdef0123456789abcdef"
DIRECTIVE = f'::figure{{id="{FIGURE_ID}"}}'


def _drawn(body: dict, **extra: object) -> dict[str, object]:
    """A drawn figure's response: the bundle reference plus the anchor,
    caption and kind the draw route echoes."""
    return {
        "figure_id": FIGURE_ID,
        "project_id": PROJECT_ID,
        "title": body["title"],
        "directive": DIRECTIVE,
        "anchor": body["name"],
        "caption": body["caption"],
        "kind": body["kind"],
        **extra,
    }


UNSOLVED_SET = ["conversion_graph", "capacity_bars"]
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


OTHER_ID = "33333333-3333-3333-3333-333333333333"


def _mock_pair(*, other_solved: bool = True) -> respx.Route:
    """Two networks: `mine` solved, `other` as asked."""
    other = {**_listing(solved=other_solved)[0], "id": OTHER_ID, "name": "other"}
    return respx.get(f"{BASE}/networks").mock(
        return_value=httpx.Response(200, json=[*_listing(solved=True), other])
    )


def _mock_compare() -> respx.Route:
    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return httpx.Response(
            201,
            json=_drawn(
                body,
                networks=[
                    {"id": i, "label": label, "solved": True}
                    for i, label in zip(
                        body["network_ids"], ["mine", "other"], strict=True
                    )
                ],
                summary={
                    "unit": "GW",
                    "reference": "mine",
                    "deltas_gw": {"other": {"wind": 2.5}},
                },
                notes=[],
            ),
        )

    return respx.post(f"{BASE}/networks/figures/compare").mock(side_effect=respond)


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
            json=_drawn(
                body, summary={"unit": "GW", "totals_gw": {"wind": 12.5}}, notes=[]
            ),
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
        if event[0] == "custom-figure":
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
                title=kind.replace("_", " "),
                caption=f"mine: {kind}",
                quantity="optimal" if "solved" in str(messages[1]) else "installed",
            )
        drawn = [_last_part(messages, "draw_network_figure", ToolReturnPart).content]
        info_part = _last_part(messages, "get_network", ToolReturnPart).content
        return _final(
            info,
            "NetworkBrief",
            {
                "network_ids": [NETWORK_ID],
                "names": [info_part["networks"][0]["name"]],
                "solved": info_part["all_solved"],
                "figures": [
                    {
                        "anchor": f"net-{kind}",
                        "figure_id": FIGURE_ID,
                        "directive": DIRECTIVE,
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
async def test_an_unsolved_network_gets_the_two_structural_charts(
    deps: TurnDeps,
) -> None:
    _mock_specs()
    _mock_listing(solved=False)
    figures = _mock_figures()

    with network_agent.override(model=FunctionModel(_sweep(UNSOLVED_SET))):
        brief = await run_network_analyst(
            deps, network_ids=[NETWORK_ID], usage=RunUsage()
        )

    assert isinstance(brief, NetworkBrief)
    assert brief.solved is False
    assert [f.anchor for f in brief.figures] == [f"net-{k}" for k in UNSOLVED_SET]
    assert brief.headline_numbers == {"unit": "GW", "totals_gw": {"wind": 12.5}}
    posted = [json.loads(c.request.content)["kind"] for c in figures.calls]
    assert posted == UNSOLVED_SET
    assert brief.figures[0].directive == DIRECTIVE
    events = _drain(deps)
    assert [e[0] for e in events] == ["custom-figure"] * 2
    assert events[0][1]["figure_id"] == FIGURE_ID
    assert events[0][1]["directive"] == DIRECTIVE


@respx.mock
async def test_a_solved_network_gets_the_flows_and_the_dispatch_too(
    deps: TurnDeps,
) -> None:
    _mock_specs()
    _mock_listing(solved=True)
    figures = _mock_figures()

    with network_agent.override(model=FunctionModel(_sweep(SOLVED_SET))):
        brief = await run_network_analyst(
            deps, network_ids=[NETWORK_ID], usage=RunUsage()
        )

    assert isinstance(brief, NetworkBrief)
    assert brief.solved is True
    assert len(brief.figures) == 4
    assert [json.loads(c.request.content)["kind"] for c in figures.calls] == SOLVED_SET
    assert len(_drain(deps)) == 4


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
                "draw_network_figure",
                kind="energy_flows",
                name="net-energy-flows",
                title="Energy flows",
            )
        seen["refusal"] = _last_part(
            messages, "draw_network_figure", ToolReturnPart
        ).content
        return _final(info, "NetworkFailure", {"error": "nothing drawn"})

    with network_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_network_analyst(
            deps, network_ids=[NETWORK_ID], usage=RunUsage()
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
                "draw_network_figure",
                kind="conversion_graph",
                name="net-structure",
                title="Structure",
            )
        seen["refusal"] = _last_part(
            messages, "draw_network_figure", ToolReturnPart
        ).content
        return _final(info, "NetworkFailure", {"error": "nothing drawn"})

    with network_agent.override(model=FunctionModel(model_fn)):
        await run_network_analyst(deps, network_ids=[NETWORK_ID], usage=RunUsage())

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
                "draw_network_figure",
                kind="capacity_map",
                name="net-capacity-map",
                title="Capacity map",
            )
        retry = _last_part(messages, "draw_network_figure", RetryPromptPart)
        seen["retry"] = retry.content if retry is not None else None
        return _final(
            info,
            "NetworkBrief",
            {
                "network_ids": [NETWORK_ID],
                "names": ["mine"],
                "solved": False,
                "gaps": ["capacity map: no bus has coordinates"],
                "plain_summary": "A small network without coordinates.",
            },
        )

    with network_agent.override(model=FunctionModel(model_fn)):
        brief = await run_network_analyst(
            deps, network_ids=[NETWORK_ID], usage=RunUsage()
        )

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
        outcome = await run_network_analyst(
            deps, network_ids=["nope"], usage=RunUsage()
        )

    assert outcome == NetworkFailure(error="not in this project")
    assert seen["info"] == {"error": "network nope is not in this project"}


async def test_an_empty_network_id_fails_without_a_model(deps: TurnDeps) -> None:
    outcome = await run_network_analyst(deps, network_ids=[""], usage=RunUsage())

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
            deps, network_ids=[NETWORK_ID], request="the cost split", usage=RunUsage()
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
        await run_network_analyst(deps, network_ids=[NETWORK_ID], usage=RunUsage())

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


# --- a set of networks --------------------------------------------------------


def _set_sweep(comparisons: list[str], kinds: list[str]):
    """A scripted analyst over two networks: get_network, the comparisons,
    the reference's own kinds, then the brief."""
    calls = {"n": 0}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_network")
        index = calls["n"] - 2
        if index < len(comparisons):
            kind = comparisons[index]
            return _call(
                "draw_comparison",
                kind=kind,
                name="net-capacity" if kind == "capacity_compare" else "net-cost",
                title=kind.replace("_", " "),
                caption=f"mine against other: {kind}",
                quantity="optimal",
            )
        index -= len(comparisons)
        if index < len(kinds):
            kind = kinds[index]
            return _call(
                "draw_network_figure",
                kind=kind,
                name=f"net-{kind}",
                title=kind,
                caption=kind,
            )
        compared = _last_part(messages, "draw_comparison", ToolReturnPart).content
        info_part = _last_part(messages, "get_network", ToolReturnPart).content
        return _final(
            info,
            "NetworkBrief",
            {
                "network_ids": [NETWORK_ID, OTHER_ID],
                "names": [n["name"] for n in info_part["networks"]],
                "solved": info_part["all_solved"],
                "figures": [],
                "headline_numbers": compared["summary"],
                "draft_bullets": ["Other holds 2.5 GW more wind than mine."],
                "gaps": [],
                "plain_summary": "Two networks.",
            },
        )

    return model_fn


@respx.mock
async def test_a_set_is_compared_then_the_reference_is_charted(deps: TurnDeps) -> None:
    _mock_specs()
    _mock_pair()
    compare = _mock_compare()
    figures = _mock_figures()
    comparisons = ["capacity_compare", "cost_compare"]
    own = ["conversion_graph", "energy_flows", "dispatch"]

    with network_agent.override(model=FunctionModel(_set_sweep(comparisons, own))):
        brief = await run_network_analyst(
            deps, network_ids=[NETWORK_ID, OTHER_ID], usage=RunUsage()
        )

    assert isinstance(brief, NetworkBrief)
    assert brief.network_ids == [NETWORK_ID, OTHER_ID]
    assert brief.names == ["mine", "other"]
    assert brief.solved is True
    assert brief.headline_numbers["deltas_gw"] == {"other": {"wind": 2.5}}
    posted = [json.loads(c.request.content) for c in compare.calls]
    assert [b["kind"] for b in posted] == comparisons
    assert all(b["network_ids"] == [NETWORK_ID, OTHER_ID] for b in posted)
    # The reference's own charts go to the reference alone.
    assert [json.loads(c.request.content)["kind"] for c in figures.calls] == own
    assert all(
        str(c.request.url).endswith(f"/networks/{NETWORK_ID}/figures")
        for c in figures.calls
    )
    assert len(_drain(deps)) == 5


@respx.mock
async def test_a_comparison_is_refused_locally_for_one_network_or_before_get_network(
    deps: TurnDeps,
) -> None:
    _mock_specs()
    _mock_listing(solved=True)
    compare = _mock_compare()
    seen: dict[str, object] = {}
    calls = {"n": 0}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call(
                "draw_comparison",
                kind="capacity_compare",
                name="net-capacity",
                title="Capacity",
            )
        if calls["n"] == 2:
            seen["early"] = _last_part(
                messages, "draw_comparison", ToolReturnPart
            ).content
            return _call("get_network")
        if calls["n"] == 3:
            return _call(
                "draw_comparison",
                kind="capacity_compare",
                name="net-capacity",
                title="Capacity",
            )
        seen["alone"] = _last_part(messages, "draw_comparison", ToolReturnPart).content
        return _final(info, "NetworkFailure", {"error": "stop"})

    with network_agent.override(model=FunctionModel(model_fn)):
        await run_network_analyst(deps, network_ids=[NETWORK_ID], usage=RunUsage())

    assert seen["early"] == {"error": "Call get_network first."}
    assert seen["alone"] == {
        "error": "a comparison needs at least two networks; use draw_network_figure"
    }
    assert not compare.calls


@respx.mock
async def test_a_cost_comparison_is_refused_locally_with_an_unsolved_member(
    deps: TurnDeps,
) -> None:
    _mock_specs()
    _mock_pair(other_solved=False)
    compare = _mock_compare()
    seen: dict[str, object] = {}
    calls = {"n": 0}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_network")
        if calls["n"] == 2:
            return _call(
                "draw_comparison", kind="cost_compare", name="net-cost", title="Cost"
            )
        seen["refusal"] = _last_part(
            messages, "draw_comparison", ToolReturnPart
        ).content
        return _final(info, "NetworkFailure", {"error": "stop"})

    with network_agent.override(model=FunctionModel(model_fn)):
        await run_network_analyst(
            deps, network_ids=[NETWORK_ID, OTHER_ID], usage=RunUsage()
        )

    assert seen["refusal"] == {
        "error": "other not solved, so the cost comparison does not apply"
    }
    assert not compare.calls


@respx.mock
async def test_a_set_prompt_names_the_networks_and_the_reference(
    deps: TurnDeps,
) -> None:
    _mock_specs()
    _mock_pair()
    seen: dict[str, str] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        seen["prompt"] = messages[0].parts[-1].content
        return _final(info, "NetworkFailure", {"error": "stop"})

    with network_agent.override(model=FunctionModel(model_fn)):
        await run_network_analyst(
            deps, network_ids=[NETWORK_ID, OTHER_ID], usage=RunUsage()
        )

    assert seen["prompt"].startswith(
        f"Networks: {NETWORK_ID}, {OTHER_ID}\nReference: {NETWORK_ID}\n"
    )


@respx.mock
async def test_a_missing_member_of_a_set_is_reported(deps: TurnDeps) -> None:
    _mock_specs()
    _mock_listing(solved=True)
    seen: dict[str, object] = {}
    calls = {"n": 0}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_network")
        seen["info"] = _last_part(messages, "get_network", ToolReturnPart).content
        return _final(info, "NetworkFailure", {"error": "stop"})

    with network_agent.override(model=FunctionModel(model_fn)):
        await run_network_analyst(
            deps, network_ids=[NETWORK_ID, OTHER_ID], usage=RunUsage()
        )

    assert seen["info"] == {"error": f"network {OTHER_ID} is not in this project"}


def test_the_instructions_name_the_comparison_kinds_and_anchor() -> None:
    for word in ["capacity_compare", "cost_compare", "net-cost", "draw_comparison"]:
        assert word in NETWORK_INSTRUCTIONS


def test_the_instructions_tie_the_anchors_to_the_report_writer() -> None:
    assert "::figure" in NETWORK_INSTRUCTIONS
    assert "picks charts up by anchor" in NETWORK_INSTRUCTIONS
