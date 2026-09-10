"""The results analyst: finds the run's network, renders the series, returns numbers.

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
RUN_ID = "8a3a2e6e-0000-0000-0000-000000000000"
RUNS_URL = f"http://app:8000/api/v1/agent/runs/{RUN_ID}"
STATUS = {
    "run_id": RUN_ID,
    "status": "COMPLETED",
    "kind": "bundle",
    "exit_code": 0,
    "network_path": "results/networks/solved.nc",
    "model": "pypsa-eur",
    "variant": "config.de.yaml",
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
    """A plotter that renders whatever card the request opens with."""
    request = str(messages[0].parts[-1].content)
    card = request.split("Request: ", 1)[1].split()[0]
    return _final(
        info,
        "PlotOutcome",
        {
            "card_used": card,
            "plot_id": card,
            "figure_id": f"1-{card}/figure.png",
            "interactive_id": f"1-{card}/figure.html",
            "caption": f"{card} for the run against the baseline.",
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
async def test_finds_the_network_renders_and_returns_the_brief(
    deps: TurnDeps,
) -> None:
    respx.get(RUNS_URL).mock(return_value=httpx.Response(200, json=STATUS))
    calls = {"n": 0}
    rendered: list[dict] = []

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_run_status")
        if calls["n"] == 2:
            return _call("plot", request="compare_runs capacity, run vs baseline")
        if calls["n"] == 3:
            rendered.append(_last_part(messages, "plot", ToolReturnPart).content)
            return _call("plot", request="energy_flows whole-system Sankey")
        rendered.append(_last_part(messages, "plot", ToolReturnPart).content)
        return _final(
            info,
            "ResultsBrief",
            {
                "run_id": RUN_ID,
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
                "draft_bullets": ["Onshore wind grows by 3.5 GW against the baseline."],
                "gaps": ["fig-capacity-map and fig-dispatch-weeks not rendered"],
                "plain_summary": "The run builds more wind than the baseline.",
            },
        )

    with (
        plotter_agent.override(model=FunctionModel(_plotter_model)),
        results_agent.override(model=FunctionModel(model_fn)),
    ):
        outcome = await run_results_analyst(
            deps,
            run_id=RUN_ID,
            question_is_delta=True,
            usage=RunUsage(),
            parent_id="analyse-1",
        )

    assert isinstance(outcome, ResultsBrief)
    assert [f.anchor for f in outcome.figures] == ["fig-result", "fig-energy-flows"]
    assert outcome.figures[0].plot_id == "compare_runs"
    assert outcome.headline_numbers == {"delta_gw": 3.5}
    events = _drain(deps)
    # The analyst's own calls sit under the dispatch; the plotter's under the
    # analyst's plot calls; every rendered figure went out as a chip.
    analyst = [
        d for n, d in events if n == "tool-call" and d["agent"] == "results_analyst"
    ]
    assert [d["name"] for d in analyst] == ["get_run_status", "plot", "plot"]
    assert all(d["parent_id"] == "analyse-1" for d in analyst)
    figures = [d for n, d in events if n == "figure"]
    assert [d["figure_id"] for d in figures] == [
        "1-compare_runs/figure.png",
        "1-energy_flows/figure.png",
    ]
    assert figures[0]["media_type"] == "image/png"


@respx.mock
async def test_plot_before_the_status_is_refused(deps: TurnDeps) -> None:
    respx.get(RUNS_URL).mock(return_value=httpx.Response(200, json=STATUS))
    calls = {"n": 0}
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("plot", request="energy_flows")
        seen["plot"] = _last_part(messages, "plot", ToolReturnPart).content
        return _final(info, "ResultsFailure", {"error": "no network"})

    with results_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_results_analyst(
            deps, run_id=RUN_ID, question_is_delta=False, usage=RunUsage()
        )

    assert isinstance(outcome, ResultsFailure)
    assert "get_run_status first" in seen["plot"]["error"]


def test_the_analyst_is_registered_for_the_context_tab() -> None:
    spec = SUBAGENTS["results_analyst"]

    assert spec.agent is results_agent
    assert spec.source == "src/agent/results_analyst.py"
    assert "fig-dispatch-weeks" in spec.instructions
