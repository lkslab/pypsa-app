"""The network analyst: reads a network by record path through the app and
renders its charts from the chart sources.

The analyst's model is scripted; the network listing, the chart render and the
specs read are stubbed at the services the tools call. No exec config and no
workdir: the analyst must work for a network the user brought.
"""

import asyncio
import json
from http import HTTPStatus

import pytest
from pydantic_ai.messages import (
    ModelResponse,
    RetryPromptPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RunUsage

from pypsa_app.backend.agent import chart_tools
from pypsa_app.backend.agent.artifact_tools import SPECS_HEADING
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.nested_agents import SUBAGENTS
from pypsa_app.backend.agent.network_analyst import (
    NETWORK_INSTRUCTIONS,
    NetworkBrief,
    NetworkFailure,
    network_agent,
    run_network_analyst,
)
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.schemas.agent import ChartPart
from pypsa_app.backend.schemas.charts import (
    ChartDefinition,
    ChartLint,
    ChartRenderRequest,
    ChartRenderResponse,
)
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.agent import artifacts, workdir_actions
from pypsa_app.backend.services.agent.results import AgentNetworkListed
from pypsa_app.backend.services.agent.turn_sink import NewPart
from tests.helpers.agent import deps_for

PROJECT_ID = "11111111-1111-1111-1111-111111111111"
NETWORK_ID = "22222222-2222-2222-2222-222222222222"
OTHER_ID = "33333333-3333-3333-3333-333333333333"


def _directive(body: dict) -> str:
    networks = json.dumps(body["networks"])
    return f"::chart{{source=\"{body['source']}\" networks='{networks}'}}"


def _rendered(body: dict) -> dict[str, object]:
    """The render route's answer: the definition echoed, a spec, a lint."""
    return {
        "definition": {
            "source": body["source"],
            # The source's own form when the request named none.
            "form": body.get("form") or "default",
            "query": body.get("query") or {},
            "networks": body["networks"],
            "facet": body.get("facet"),
        },
        "spec": {"option": {"series": []}},
        "networks": [{"id": p, "name": p} for p in body["networks"]],
        "directive": _directive(body),
        "title": body["source"].replace("_", " ").capitalize(),
        "lint": {
            "x": "carrier",
            "series": None,
            "series_count": 1,
            "points": 3,
            "unit": "GW",
            "notes": [],
            "facet": body.get("facet"),
            "panels": len(body["networks"]) if body.get("facet") else 1,
        },
    }


# (source, form) per anchor of the basic set, in order.
UNSOLVED_SET = [("conversion_graph", None), ("statistics", "bar")]
SOLVED_SET = [*UNSOLVED_SET, ("sankey", None), ("statistics", "area")]
ANCHORS = ["net-structure", "net-capacity", "net-energy-flows", "net-dispatch"]


def _listing(*, solved: bool) -> list[dict]:
    return [
        {
            "path": NETWORK_ID,
            "name": "mine",
            "solved": solved,
            "run_id": None,
            "snapshots": {"count": 8760, "start": None, "end": None, "freq": "h"},
            "bus_carriers": ["AC"],
            "countries": ["DE"],
        }
    ]


def _serve_listing(monkeypatch: pytest.MonkeyPatch, rows: list[dict]) -> None:
    monkeypatch.setattr(
        workdir_actions,
        "list_networks",
        lambda _access: [AgentNetworkListed.model_validate(row) for row in rows],
    )


def _mock_listing(monkeypatch: pytest.MonkeyPatch, *, solved: bool) -> None:
    _serve_listing(monkeypatch, _listing(solved=solved))


def _mock_pair(monkeypatch: pytest.MonkeyPatch, *, other_solved: bool = True) -> None:
    """Two networks: `mine` solved, `other` as asked."""
    other = {**_listing(solved=other_solved)[0], "path": OTHER_ID, "name": "other"}
    _serve_listing(monkeypatch, [*_listing(solved=True), other])


def _mock_specs(monkeypatch: pytest.MonkeyPatch, *, readable: bool = True) -> None:
    def read(_session: object, name: str) -> str:
        assert name == "specs.yaml"
        if not readable:
            raise DomainError("Artifact not found", status_code=HTTPStatus.NOT_FOUND)
        return "schema_version: '1'\nkeys: {}\n"

    monkeypatch.setattr(artifacts, "read_artifact", read)


class _Render:
    """The chart service stand-in: the requests it rendered, as JSON bodies."""

    def __init__(self) -> None:
        self.calls: list[dict] = []


def _mock_render(
    monkeypatch: pytest.MonkeyPatch, *, refuse: frozenset[str] = frozenset()
) -> _Render:
    render = _Render()

    def respond(_project: object, request: ChartRenderRequest) -> ChartRenderResponse:
        body = request.model_dump(mode="json")
        if body["source"] in refuse:
            raise DomainError(
                f"{body['source']}: no bus has coordinates", status_code=422
            )
        render.calls.append(body)
        rendered = _rendered(body)
        return ChartRenderResponse.model_construct(
            definition=ChartDefinition.model_construct(**rendered["definition"]),
            spec=None,
            networks=[],
            directive=rendered["directive"],
            title=rendered["title"],
            lint=ChartLint.model_validate(rendered["lint"]),
        )

    monkeypatch.setattr(chart_tools, "render_chart_response", respond)
    return render


@pytest.fixture
def deps(engine_db) -> TurnDeps:
    return deps_for(
        engine_db,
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


def _drain(deps: TurnDeps) -> list[ChartPart]:
    """The chart chips the analyst's renders add to the message; the other
    forwarded events are `run_nested`'s business and left out."""
    assert deps.events is not None
    chips = []
    while not deps.events.empty():
        event = deps.events.get_nowait()
        if isinstance(event, NewPart) and isinstance(event.part, ChartPart):
            chips.append(event.part)
    return chips


def _posted(render: _Render) -> list[dict]:
    return render.calls


def _sweep(charts: list[tuple[str, str | None]], *, gaps: list[str] | None = None):
    """A scripted analyst: get_network, one create_chart per chart, then the brief."""
    calls = {"n": 0}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_network")
        index = calls["n"] - 2
        if index < len(charts):
            source, form = charts[index]
            anchor = ANCHORS[index]
            return _call(
                "create_chart",
                source=source,
                form=form,
                query={"metric": "optimal_capacity"} if source == "statistics" else {},
                name=anchor,
                title=anchor.replace("-", " "),
                caption=f"mine: {anchor}",
            )
        rendered = [
            part.content
            for message in messages
            for part in getattr(message, "parts", [])
            if isinstance(part, ToolReturnPart) and part.tool_name == "create_chart"
        ]
        info_part = _last_part(messages, "get_network", ToolReturnPart).content
        return _final(
            info,
            "NetworkBrief",
            {
                "network_paths": [NETWORK_ID],
                "names": [info_part["networks"][0]["name"]],
                "solved": info_part["all_solved"],
                "figures": [
                    {
                        "anchor": ANCHORS[i],
                        "directive": rendered[i]["directive"],
                        "caption": f"mine: {ANCHORS[i]}",
                    }
                    for i in range(len(charts))
                ],
                "headline_numbers": {"capacity_gw": 12.5},
                "gaps": gaps or [],
                "plain_summary": "A small network.",
            },
        )

    return model_fn


async def test_an_unsolved_network_gets_the_two_structural_charts(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_listing(monkeypatch, solved=False)
    _mock_specs(monkeypatch)
    render = _mock_render(monkeypatch)
    model = FunctionModel(_sweep(UNSOLVED_SET))

    with network_agent.override(model=model):
        brief = await run_network_analyst(
            deps, network_paths=[NETWORK_ID], usage=RunUsage()
        )

    assert isinstance(brief, NetworkBrief)
    assert [f.anchor for f in brief.figures] == ANCHORS[:2]
    assert brief.solved is False
    assert [(b["source"], b["form"]) for b in _posted(render)] == UNSOLVED_SET
    assert all(b["networks"] == [NETWORK_ID] for b in _posted(render))
    assert brief.figures[0].directive.startswith("::chart{")
    chips = _drain(deps)
    assert len(chips) == 2
    assert [c.directive for c in chips] == [f.directive for f in brief.figures]
    assert str(chips[0].project_id) == PROJECT_ID


async def test_a_solved_network_gets_the_flows_and_the_dispatch_too(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_listing(monkeypatch, solved=True)
    _mock_specs(monkeypatch)
    render = _mock_render(monkeypatch)
    model = FunctionModel(_sweep(SOLVED_SET))

    with network_agent.override(model=model):
        brief = await run_network_analyst(
            deps, network_paths=[NETWORK_ID], usage=RunUsage()
        )

    assert isinstance(brief, NetworkBrief)
    assert len(brief.figures) == 4
    assert [(b["source"], b["form"]) for b in _posted(render)] == SOLVED_SET
    assert len(_drain(deps)) == 4


async def test_a_solved_only_source_is_refused_locally_on_an_unsolved_network(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_listing(monkeypatch, solved=False)
    _mock_specs(monkeypatch)
    render = _mock_render(monkeypatch)
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return _call("get_network")
        if _last_part(messages, "create_chart", ToolReturnPart) is None:
            return _call(
                "create_chart",
                source="sankey",
                name="net-energy-flows",
                title="Flows",
            )
        seen["refusal"] = _last_part(messages, "create_chart", ToolReturnPart).content
        return _final(info, "NetworkFailure", {"error": "unsolved"})

    with network_agent.override(model=FunctionModel(model_fn)):
        await run_network_analyst(deps, network_paths=[NETWORK_ID], usage=RunUsage())

    assert seen["refusal"] == {"error": "mine not solved, so sankey does not apply"}
    assert not render.calls


async def test_a_render_before_get_network_is_refused(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_listing(monkeypatch, solved=True)
    _mock_specs(monkeypatch)
    render = _mock_render(monkeypatch)
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return _call(
                "create_chart",
                source="conversion_graph",
                name="net-structure",
                title="Structure",
            )
        seen["refusal"] = _last_part(messages, "create_chart", ToolReturnPart).content
        return _final(info, "NetworkFailure", {"error": "stop"})

    with network_agent.override(model=FunctionModel(model_fn)):
        await run_network_analyst(deps, network_paths=[NETWORK_ID], usage=RunUsage())

    assert seen["refusal"] == {"error": "Call get_network first."}
    assert not render.calls


async def test_a_refused_render_comes_back_as_an_error_to_fix(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_listing(monkeypatch, solved=True)
    _mock_specs(monkeypatch)
    _mock_render(monkeypatch, refuse=frozenset({"capacity_map"}))
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return _call("get_network")
        if _last_part(messages, "create_chart", ToolReturnPart) is None:
            return _call(
                "create_chart",
                source="capacity_map",
                name="net-capacity-map",
                title="Map",
            )
        seen["error"] = _last_part(messages, "create_chart", ToolReturnPart).content
        seen["retry"] = _last_part(messages, "create_chart", RetryPromptPart)
        return _final(info, "NetworkFailure", {"error": "no map"})

    with network_agent.override(model=FunctionModel(model_fn)):
        await run_network_analyst(deps, network_paths=[NETWORK_ID], usage=RunUsage())

    assert seen["error"] == {"error": "capacity_map: no bus has coordinates"}
    assert seen["retry"] is None
    assert _drain(deps) == []


async def test_an_unknown_network_is_reported(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_listing(monkeypatch, solved=True)
    _mock_specs(monkeypatch)
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return _call("get_network")
        seen["info"] = _last_part(messages, "get_network", ToolReturnPart).content
        return _final(info, "NetworkFailure", {"error": "not found"})

    with network_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_network_analyst(
            deps, network_paths=["nope"], usage=RunUsage()
        )

    assert isinstance(outcome, NetworkFailure)
    assert seen["info"] == {"error": "network nope is not in this project"}


async def test_an_empty_network_id_fails_without_a_model(deps: TurnDeps) -> None:
    outcome = await run_network_analyst(deps, network_paths=[""], usage=RunUsage())

    assert outcome == NetworkFailure(error="no network path given")


async def test_the_request_and_the_specs_frame_the_analyst(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_listing(monkeypatch, solved=True)
    _mock_specs(monkeypatch)
    seen: dict[str, str] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        seen["prompt"] = messages[0].parts[0].content
        return _final(info, "NetworkFailure", {"error": "stop"})

    with network_agent.override(model=FunctionModel(model_fn)):
        await run_network_analyst(
            deps,
            network_paths=[NETWORK_ID],
            request="the total cost",
            usage=RunUsage(),
        )

    prompt = seen["prompt"]
    assert prompt.startswith(f"Network: {NETWORK_ID}\nRequest: the total cost\n")
    assert SPECS_HEADING in prompt
    assert "no keys settled yet" in prompt


async def test_an_unreadable_specs_leaves_the_framing_out(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_listing(monkeypatch, solved=True)
    _mock_specs(monkeypatch, readable=False)
    seen: dict[str, str] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        seen["prompt"] = messages[0].parts[0].content
        return _final(info, "NetworkFailure", {"error": "stop"})

    with network_agent.override(model=FunctionModel(model_fn)):
        await run_network_analyst(deps, network_paths=[NETWORK_ID], usage=RunUsage())

    assert seen["prompt"].endswith(f"{SPECS_HEADING}\nno specs readable")


def test_the_analyst_is_registered_for_the_context_tab() -> None:
    spec = SUBAGENTS["network_analyst"]

    assert spec.agent is network_agent
    assert spec.instructions == NETWORK_INSTRUCTIONS
    assert (
        spec.source == "src/pypsa_app/backend/agent/context/agents/network_analyst.md"
    )
    assert (
        list(SUBAGENTS).index("network_analyst")
        == list(SUBAGENTS).index("results_analyst") + 1
    )


def test_the_instructions_name_every_source_and_anchor() -> None:
    text = NETWORK_INSTRUCTIONS
    for anchor in [*ANCHORS, "net-capacity-map", "net-cost", "net-extra"]:
        assert anchor in text
    for source in [
        "conversion_graph",
        "sankey",
        "capacity_map",
        "cost_treemap",
        "statistics",
    ]:
        assert source in text
    assert "create_chart" in text
    assert "list_chart_sources" in text
    assert "network_statistics" in text
    assert "draw_network_figure" not in text
    assert "::figure" not in text


def test_the_instructions_answer_cost_energy_and_sanity_from_the_network() -> None:
    text = NETWORK_INSTRUCTIONS
    assert "system_cost" in text
    assert "capex plus opex" in text
    assert "no objective" in text
    assert "supply" in text
    assert "sanity check" in text
    assert "curtailment share" in text


def test_the_instructions_keep_time_off_bars_and_read_the_lint() -> None:
    text = NETWORK_INSTRUCTIONS
    assert "never a bar chart" in text
    assert "lint" in text
    assert "facet" in text


async def test_a_set_is_compared_then_the_reference_is_charted(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_pair(monkeypatch)
    _mock_specs(monkeypatch)
    render = _mock_render(monkeypatch)
    plan = [
        ("net-capacity", "statistics", "bar", "network", [NETWORK_ID, OTHER_ID]),
        ("net-cost", "statistics", "stacked_bar", "network", [NETWORK_ID, OTHER_ID]),
        ("net-structure", "conversion_graph", None, None, [NETWORK_ID]),
    ]
    calls = {"n": 0}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_network")
        index = calls["n"] - 2
        if index < len(plan):
            anchor, source, form, facet, networks = plan[index]
            return _call(
                "create_chart",
                source=source,
                form=form,
                facet=facet,
                networks=networks,
                query={"metric": "optimal_capacity"} if source == "statistics" else {},
                name=anchor,
                title=anchor,
            )
        return _final(
            info,
            "NetworkBrief",
            {
                "network_paths": [NETWORK_ID, OTHER_ID],
                "names": ["mine", "other"],
                "solved": True,
                "figures": [],
                "headline_numbers": {},
                "gaps": [],
                "plain_summary": "Two networks.",
            },
        )

    with network_agent.override(model=FunctionModel(model_fn)):
        brief = await run_network_analyst(
            deps, network_paths=[NETWORK_ID, OTHER_ID], usage=RunUsage()
        )

    assert isinstance(brief, NetworkBrief)
    posted = _posted(render)
    assert [(b["facet"], b["networks"]) for b in posted] == [
        ("network", [NETWORK_ID, OTHER_ID]),
        ("network", [NETWORK_ID, OTHER_ID]),
        (None, [NETWORK_ID]),
    ]
    # One chip per render, in order (net-capacity, net-cost, net-structure).
    assert [(c.definition.source, c.definition.form) for c in _drain(deps)] == [
        ("statistics", "bar"),
        ("statistics", "stacked_bar"),
        ("conversion_graph", "default"),
    ]


async def test_a_network_outside_the_set_is_refused_locally(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_pair(monkeypatch)
    _mock_specs(monkeypatch)
    render = _mock_render(monkeypatch)
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return _call("get_network")
        if _last_part(messages, "create_chart", ToolReturnPart) is None:
            return _call(
                "create_chart",
                source="conversion_graph",
                networks=["elsewhere"],
                name="net-structure",
                title="Structure",
            )
        seen["refusal"] = _last_part(messages, "create_chart", ToolReturnPart).content
        return _final(info, "NetworkFailure", {"error": "stop"})

    with network_agent.override(model=FunctionModel(model_fn)):
        await run_network_analyst(
            deps, network_paths=[NETWORK_ID, OTHER_ID], usage=RunUsage()
        )

    assert seen["refusal"] == {
        "error": "network elsewhere is not among the ones to chart"
    }
    assert not render.calls


async def test_a_solved_only_source_is_refused_with_an_unsolved_member(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_pair(monkeypatch, other_solved=False)
    _mock_specs(monkeypatch)
    render = _mock_render(monkeypatch)
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return _call("get_network")
        if _last_part(messages, "create_chart", ToolReturnPart) is None:
            return _call(
                "create_chart",
                source="cost_treemap",
                networks=[OTHER_ID],
                name="net-cost",
                title="Cost",
            )
        seen["refusal"] = _last_part(messages, "create_chart", ToolReturnPart).content
        return _final(info, "NetworkFailure", {"error": "stop"})

    with network_agent.override(model=FunctionModel(model_fn)):
        await run_network_analyst(
            deps, network_paths=[NETWORK_ID, OTHER_ID], usage=RunUsage()
        )

    assert seen["refusal"] == {
        "error": "other not solved, so cost_treemap does not apply"
    }
    assert not render.calls
