"""The results analyst: finds the set's networks, renders the series, returns numbers.

Both nested agents are scripted: the analyst's own model, and the plotter it
dispatches for every figure. The run status back-channel is stubbed by respx.
"""

import asyncio

import httpx
import pytest
import respx
from pydantic_ai.messages import ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RunUsage

from agent.deps import TurnDeps
from agent.plotter import plotter_agent
from agent.results_analyst import (
    ResultsBrief,
    ResultsFailure,
    results_agent,
    run_results_analyst,
)
from agent.schemas import ProjectDirInfo
from agent.subagents import SUBAGENTS

PROJECT_ID = "11111111-1111-1111-1111-111111111111"
REF_ID = "8a3a2e6e-0000-0000-0000-000000000000"
TIGHT_ID = "8a3a2e6e-0000-0000-0000-000000000001"
RUNS_URL = "http://app:8000/api/v1/agent/runs/"


def _status(run_id: str, scenario: str, *, network: bool = True) -> dict:
    return {
        "run_id": run_id,
        "status": "COMPLETED" if network else "RUNNING",
        "kind": "bundle",
        "exit_code": 0,
        "network_path": f"results/{scenario}/networks/solved_2040.nc"
        if network
        else None,
        "model": "pypsa-eur",
        "scenario": scenario,
        "submission": 1,
        "siblings": [],
    }


@pytest.fixture
async def deps():
    async with httpx.AsyncClient() as http:
        deps = TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            project=ProjectDirInfo(
                project_id=PROJECT_ID,
                workdir=f"/nonexistent/projects/{PROJECT_ID}",
                stage="post-oracle",
            ),
            events=asyncio.Queue(),
        )
        # plot_impl guards on a configured model; the overrides below mean it
        # is never called.
        deps.model = object()  # type: ignore[assignment]
        yield deps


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


def _plotter_model(messages, info: AgentInfo) -> ModelResponse:
    """A plotter that renders whatever card the request opens with, echoing
    the sources it was dispatched with into the caption."""
    prompt = str(messages[0].parts[-1].content)
    card = prompt.split("Request: ", 1)[1].split()[0]
    sources = prompt.split("Sources: ", 1)[1].split("\n", 1)[0]
    return _final(
        info,
        "PlotOutcome",
        {
            "card_used": card,
            "plot_id": card,
            "figure_id": f"1-{card}/figure.png",
            "interactive_id": f"1-{card}/figure.html",
            "caption": f"{card} on {sources}",
            "params": {},
            "numbers": {"delta_gw": 3.5},
        },
    )


def _drain(deps: TurnDeps) -> list[tuple[str, dict]]:
    assert deps.events is not None
    events = []
    while not deps.events.empty():
        events.append(deps.events.get_nowait())
    return events


@respx.mock
async def test_finds_the_networks_renders_and_returns_the_brief(
    deps: TurnDeps,
) -> None:
    respx.get(RUNS_URL + REF_ID).mock(
        return_value=httpx.Response(200, json=_status(REF_ID, "reference"))
    )
    respx.get(RUNS_URL + TIGHT_ID).mock(
        return_value=httpx.Response(200, json=_status(TIGHT_ID, "tight-cap"))
    )
    calls = {"n": 0}
    rendered: list[dict] = []
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_runs")
        if calls["n"] == 2:
            seen["runs"] = _last_part(messages, "get_runs", ToolReturnPart).content
            return _call(
                "plot",
                request="compare_scenarios capacity across the set",
                runs=[REF_ID, TIGHT_ID],
            )
        if calls["n"] == 3:
            rendered.append(_last_part(messages, "plot", ToolReturnPart).content)
            return _call("plot", request="energy_flows whole-system Sankey")
        rendered.append(_last_part(messages, "plot", ToolReturnPart).content)
        return _final(
            info,
            "ResultsBrief",
            {
                "run_ids": [REF_ID, TIGHT_ID],
                "primary_run_id": TIGHT_ID,
                "scenarios": ["reference", "tight-cap"],
                "figures": [
                    {
                        "anchor": "fig-result",
                        "plot_id": rendered[0]["plot_id"],
                        "figure_id": rendered[0]["figure_id"],
                        "interactive_id": rendered[0]["interactive_id"],
                        "caption": rendered[0]["caption"],
                        "numbers": rendered[0]["numbers"],
                    },
                    {
                        "anchor": "fig-energy-flows",
                        "plot_id": rendered[1]["plot_id"],
                        "figure_id": rendered[1]["figure_id"],
                        "caption": rendered[1]["caption"],
                    },
                ],
                "headline_numbers": {"delta_gw": 3.5},
                "draft_bullets": ["Onshore wind grows by 3.5 GW in the tight cap."],
                "gaps": ["fig-capacity-map and fig-dispatch-weeks not rendered"],
                "plain_summary": "The tight cap builds more wind.",
            },
        )

    with (
        plotter_agent.override(model=FunctionModel(_plotter_model)),
        results_agent.override(model=FunctionModel(model_fn)),
    ):
        outcome = await run_results_analyst(
            deps,
            run_ids=[REF_ID, TIGHT_ID],
            primary=TIGHT_ID,
            usage=RunUsage(),
            parent_id="analyse-1",
        )

    assert isinstance(outcome, ResultsBrief)
    assert [f.anchor for f in outcome.figures] == ["fig-result", "fig-energy-flows"]
    assert outcome.figures[0].plot_id == "compare_scenarios"
    assert outcome.headline_numbers == {"delta_gw": 3.5}
    # get_runs lists the set in order and names the primary.
    assert [r["scenario"] for r in seen["runs"]["runs"]] == ["reference", "tight-cap"]
    assert seen["runs"]["primary"] == TIGHT_ID
    assert seen["runs"]["not_ready"] == []
    # The set card was dispatched with both runs, labelled by scenario; the
    # single card with the primary alone.
    assert REF_ID in rendered[0]["caption"]
    assert TIGHT_ID in rendered[0]["caption"]
    assert '"label": "reference"' in rendered[0]["caption"]
    assert TIGHT_ID in rendered[1]["caption"]
    assert REF_ID not in rendered[1]["caption"]
    events = _drain(deps)
    analyst = [
        d for n, d in events if n == "tool-call" and d["agent"] == "results_analyst"
    ]
    assert [d["name"] for d in analyst] == ["get_runs", "plot", "plot"]
    assert all(d["parent_id"] == "analyse-1" for d in analyst)
    figures = [d for n, d in events if n == "figure"]
    assert [d["figure_id"] for d in figures] == [
        "1-compare_scenarios/figure.png",
        "1-energy_flows/figure.png",
    ]
    assert figures[0]["media_type"] == "image/png"


@respx.mock
async def test_plot_before_get_runs_is_refused(deps: TurnDeps) -> None:
    respx.get(RUNS_URL + REF_ID).mock(
        return_value=httpx.Response(200, json=_status(REF_ID, "study"))
    )
    calls = {"n": 0}
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("plot", request="energy_flows")
        seen["plot"] = _last_part(messages, "plot", ToolReturnPart).content
        return _final(info, "ResultsFailure", {"error": "no network"})

    with results_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_results_analyst(deps, run_ids=[REF_ID], usage=RunUsage())

    assert isinstance(outcome, ResultsFailure)
    assert "get_runs first" in seen["plot"]["error"]


@respx.mock
async def test_a_run_without_a_network_is_reported_not_drawn(deps: TurnDeps) -> None:
    respx.get(RUNS_URL + REF_ID).mock(
        return_value=httpx.Response(200, json=_status(REF_ID, "reference"))
    )
    respx.get(RUNS_URL + TIGHT_ID).mock(
        return_value=httpx.Response(
            200, json=_status(TIGHT_ID, "tight-cap", network=False)
        )
    )
    calls = {"n": 0}
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_runs")
        if calls["n"] == 2:
            seen["runs"] = _last_part(messages, "get_runs", ToolReturnPart).content
            return _call("plot", request="energy_flows", runs=[TIGHT_ID])
        seen["plot"] = _last_part(messages, "plot", ToolReturnPart).content
        return _final(info, "ResultsFailure", {"error": "tight-cap has no network"})

    with results_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_results_analyst(
            deps, run_ids=[REF_ID, TIGHT_ID], usage=RunUsage()
        )

    assert isinstance(outcome, ResultsFailure)
    assert seen["runs"]["not_ready"] == [f"{TIGHT_ID} (tight-cap): no network yet"]
    assert "has no network to draw" in seen["plot"]["error"]


async def test_an_empty_set_fails_without_a_model(deps: TurnDeps) -> None:
    outcome = await run_results_analyst(deps, run_ids=[], usage=RunUsage())

    assert isinstance(outcome, ResultsFailure)


def test_the_analyst_is_registered_for_the_context_tab() -> None:
    spec = SUBAGENTS["results_analyst"]

    assert spec.agent is results_agent
    assert spec.source == "src/agent/results_analyst.py"
    assert "fig-dispatch-weeks" in spec.instructions
    assert "compare_scenarios" in spec.instructions
