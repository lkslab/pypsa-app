"""The results analyst: finds the set's networks, charts them, returns numbers.

The analyst's model is scripted; the run status and figure back-channels
are stubbed by respx, and the python executor records what it was asked to
run.
"""

import asyncio
import json
from http import HTTPStatus
from pathlib import Path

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
from agent.results_analyst import (
    RESULTS_INSTRUCTIONS,
    ResultsBrief,
    ResultsFailure,
    results_agent,
    run_results_analyst,
)
from agent_contract.schemas import ExecConfig, ProjectDirInfo
from runner.percall.executor import ExecResult

PROJECT_ID = "11111111-1111-1111-1111-111111111111"
RUN_ID = "8a3a2e6e-0000-0000-0000-000000000000"
BASE = "http://app:8000/api/v1/agent"
RUNS_URL = f"{BASE}/runs/"
CHART_ID = "0123456789abcdef0123456789abcdef"
DIRECTIVE = f'::figure{{id="{CHART_ID}"}}'


def _bundle(**extra: object) -> dict[str, object]:
    """A drawn figure's response: the bundle reference plus what the draw
    route adds (anchor, caption, kind)."""
    return {
        "figure_id": CHART_ID,
        "project_id": PROJECT_ID,
        "title": "Chart",
        "directive": DIRECTIVE,
        **extra,
    }


SPECS = """\
schema_version: "1"
keys:
  question:
    value: "How much offshore wind does Germany need by 2040?"
    why: "user's words"
  extraction:
    value: "optimised offshore wind capacity by scenario"
    why: "the question's quantity"
  carriers:
    value: [offwind-ac, offwind-dc]
    why: "the question names offshore wind"
  scenarios:
    value: {reference: {}, tight-cap: {co2: 0.05}}
    why: "sensitivity"
"""


def _mock_specs(status: int = 200) -> respx.Route:
    ok = status == HTTPStatus.OK
    body = {"name": "specs.yaml", "content": SPECS} if ok else {"detail": "no"}
    return respx.get(f"{BASE}/artifacts/specs.yaml").mock(
        return_value=httpx.Response(status, json=body)
    )


@pytest.fixture(autouse=True)
def _idle_live_run():
    """Every test runs with no live run, so the exec seam stays writable."""
    with respx.mock(assert_all_called=False) as router:
        router.get(f"{BASE}/workdir/live-run").mock(
            return_value=httpx.Response(
                200,
                json={
                    "run_id": None,
                    "status": None,
                    "name": None,
                    "cancellable": False,
                },
            )
        )
        yield


class RecordingExecutor:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def write_text(self, path: str, content: str, cwd: Path) -> None:
        target = cwd / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    async def run(
        self,
        argv,
        cwd,
        timeout,  # noqa: ASYNC109 matches the Executor protocol
        output_cap,
        *,
        job="tool",
        stage=None,
        workdir_readonly=False,
    ):
        self.calls.append({"argv": argv, "cwd": cwd, "job": job})
        return ExecResult(
            stdout='{"onwind_gw": {"reference": 91.2, "tight-cap": 94.7}}',
            stderr="",
            exit_code=0,
            truncated=False,
            timed_out=False,
        )


# What the settlement found on the tight-cap case, as the route serves it.
TIGHT_FINDINGS = [
    {"level": "warn", "code": "scenario-no-effect", "msg": "solved like the reference"}
]


def _status(run_id: str, scenarios: list[tuple[str, bool]]) -> dict:
    """A bundle run's status: one run, every scenario with its network; the
    tight-cap case carries the settlement's warn line."""
    return {
        "run_id": run_id,
        "status": "COMPLETED",
        "kind": "bundle",
        "exit_code": 0,
        "model": "pypsa-eur",
        "submission": 1,
        "scenarios": [
            {
                "name": name,
                "network_path": f"results/{name}/networks/solved_2040.nc"
                if network
                else None,
                "verdict": "pass" if network else None,
                "findings": TIGHT_FINDINGS if name == "tight-cap" else [],
            }
            for name, network in scenarios
        ],
        "verdict": None,
        "failed_scenarios": [],
        # The route's failure fields, null on a run that ended cleanly.
        "status_reason": None,
        "error": None,
        "failed_job": None,
    }


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    root = tmp_path / "projects" / PROJECT_ID
    root.mkdir(parents=True)
    return root


@pytest.fixture
async def deps(workdir: Path):
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            project=ProjectDirInfo(
                project_id=PROJECT_ID, workdir=str(workdir), stage="post-oracle"
            ),
            exec_config=ExecConfig(
                python="python3",
                timeout=30,
                output_cap=4096,
                default_repo_url="x",
                dryrun_timeout=300,
                report_run_timeout=600,
            ),
            executor=RecordingExecutor(),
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


def _call(tool: str, **args: object) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(tool_name=tool, args=args)])


def _drain(deps: TurnDeps) -> list[tuple[str, dict]]:
    assert deps.events is not None
    events = []
    while not deps.events.empty():
        events.append(deps.events.get_nowait())
    return events


def _mock_figures() -> respx.Route:
    """The project-figures back channel: a hand-written figure.json posted as
    a scriptless bundle; the response echoes the meta's title."""

    def respond(request: httpx.Request) -> httpx.Response:
        body = request.content.decode(errors="replace")
        meta = json.loads(body.split('name="meta"\r\n\r\n')[1].split("\r\n")[0])
        return httpx.Response(201, json=_bundle(title=meta["title"]))

    return respx.post(f"{BASE}/project-figures").mock(side_effect=respond)


@respx.mock
async def test_finds_the_networks_charts_and_returns_the_brief(
    deps: TurnDeps, workdir: Path
) -> None:
    _mock_specs()
    respx.get(RUNS_URL + RUN_ID).mock(
        return_value=httpx.Response(
            200, json=_status(RUN_ID, [("reference", True), ("tight-cap", True)])
        )
    )
    figures = _mock_figures()
    calls = {"n": 0}
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_scenarios")
        if calls["n"] == 2:
            seen["scenarios"] = _last_part(
                messages, "get_scenarios", ToolReturnPart
            ).content
            return _call("run_python", script="import pypsa; print('{}')")
        if calls["n"] == 3:
            seen["python"] = _last_part(messages, "run_python", ToolReturnPart).content
            return _call(
                "write_file",
                path=".pypsa-app/charts/fig-result.json",
                content='{"version": 1, "option": {}, "datasets": {}}',
            )
        if calls["n"] == 4:
            return _call(
                "attach_figure",
                path=".pypsa-app/charts/fig-result.json",
                name="fig-result",
                title="Onshore wind by scenario",
                caption="Onshore wind, reference against tight cap.",
            )
        seen["attach"] = _last_part(messages, "attach_figure", ToolReturnPart).content
        return _final(
            info,
            "ResultsBrief",
            {
                "run_id": RUN_ID,
                "primary_scenario": "tight-cap",
                "scenarios": ["reference", "tight-cap"],
                "figures": [
                    {
                        "anchor": "fig-result",
                        "figure_id": seen["attach"]["figure_id"],
                        "directive": seen["attach"]["directive"],
                        "caption": "Onshore wind, reference against tight cap.",
                        "headline": "The tight cap builds more wind",
                        "gist": "Onshore wind grows by 3.5 GW in the tight cap.",
                        "numbers": {
                            "onwind_gw": {"reference": 91.2, "tight-cap": 94.7}
                        },
                    }
                ],
                "headline_numbers": {"onwind_delta_gw": 3.5},
                "gaps": ["fig-capacity-map, fig-energy-flows, fig-dispatch-weeks"],
                "plain_summary": "The tight cap builds more wind.",
            },
        )

    with results_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_results_analyst(
            deps,
            run_id=RUN_ID,
            primary="tight-cap",
            usage=RunUsage(),
            parent_id="analyse-1",
        )

    assert isinstance(outcome, ResultsBrief)
    assert [f.anchor for f in outcome.figures] == ["fig-result"]
    assert outcome.figures[0].figure_id == CHART_ID
    assert outcome.figures[0].directive == DIRECTIVE
    assert outcome.headline_numbers == {"onwind_delta_gw": 3.5}
    # get_scenarios lists the set in order and names the primary and the reference.
    listed = seen["scenarios"]
    assert [s["name"] for s in listed["scenarios"]] == ["reference", "tight-cap"]
    assert listed["scenarios"][1]["network_path"] == (
        "results/tight-cap/networks/solved_2040.nc"
    )
    assert listed["primary"] == "tight-cap"
    assert listed["reference"] == "reference"
    assert listed["not_ready"] == []
    # The settlement's findings reach the analyst as one line each.
    assert listed["scenarios"][0]["findings"] == []
    assert listed["scenarios"][1]["findings"] == [
        "scenario-no-effect: solved like the reference"
    ]
    # The script ran in the checkout and its stdout came back verbatim.
    assert seen["python"]["exit_code"] == 0
    assert "onwind_gw" in seen["python"]["stdout"]
    assert deps.executor.calls[0]["cwd"] == workdir  # type: ignore[union-attr]
    # The chart was written in the checkout and stored as a bundle.
    assert (workdir / ".pypsa-app" / "charts" / "fig-result.json").is_file()
    assert figures.called
    assert seen["attach"]["title"] == "Onshore wind by scenario"
    events = _drain(deps)
    analyst = [
        d for n, d in events if n == "tool-call" and d["agent"] == "results_analyst"
    ]
    assert [d["name"] for d in analyst] == [
        "get_scenarios",
        "run_python",
        "write_file",
        "attach_figure",
    ]
    assert all(d["parent_id"] == "analyse-1" for d in analyst)
    chips = [d for n, d in events if n == "custom-figure"]
    assert [d["figure_id"] for d in chips] == [CHART_ID]
    assert chips[0]["directive"] == DIRECTIVE
    assert chips[0]["project_id"] == PROJECT_ID


@respx.mock
async def test_run_python_before_get_scenarios_is_refused(deps: TurnDeps) -> None:
    _mock_specs()
    respx.get(RUNS_URL + RUN_ID).mock(
        return_value=httpx.Response(200, json=_status(RUN_ID, [("study", True)]))
    )
    calls = {"n": 0}
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("run_python", script="print(1)")
        seen["python"] = _last_part(messages, "run_python", ToolReturnPart).content
        return _final(info, "ResultsFailure", {"error": "no network"})

    with results_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_results_analyst(deps, run_id=RUN_ID, usage=RunUsage())

    assert isinstance(outcome, ResultsFailure)
    assert "get_scenarios first" in seen["python"]["error"]
    assert deps.executor.calls == []  # type: ignore[union-attr]


@respx.mock
async def test_a_scenario_without_a_network_is_reported(deps: TurnDeps) -> None:
    _mock_specs()
    respx.get(RUNS_URL + RUN_ID).mock(
        return_value=httpx.Response(
            200, json=_status(RUN_ID, [("reference", True), ("tight-cap", False)])
        )
    )
    calls = {"n": 0}
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_scenarios")
        seen["scenarios"] = _last_part(
            messages, "get_scenarios", ToolReturnPart
        ).content
        return _final(info, "ResultsFailure", {"error": "tight-cap has no network"})

    with results_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_results_analyst(deps, run_id=RUN_ID, usage=RunUsage())

    assert isinstance(outcome, ResultsFailure)
    assert seen["scenarios"]["not_ready"] == ["tight-cap: no network yet"]
    # The primary defaults to the reference.
    assert seen["scenarios"]["primary"] == "reference"


@respx.mock
async def test_an_unreadable_run_is_reported_as_an_error(deps: TurnDeps) -> None:
    _mock_specs()
    respx.get(RUNS_URL + RUN_ID).mock(
        return_value=httpx.Response(404, json={"detail": "Run not found"})
    )
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return _call("get_scenarios")
        seen["scenarios"] = _last_part(
            messages, "get_scenarios", ToolReturnPart
        ).content
        return _final(info, "ResultsFailure", {"error": "no run"})

    with results_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_results_analyst(deps, run_id=RUN_ID, usage=RunUsage())

    assert isinstance(outcome, ResultsFailure)
    assert "Run not found" in seen["scenarios"]["error"]


@respx.mock
async def test_a_rejected_chart_is_retried_with_the_findings(deps: TurnDeps) -> None:
    """A 422 from the figure back-channel is a ModelRetry carrying the
    validator's findings, so the analyst rewrites and attaches again."""
    _mock_specs()
    respx.get(RUNS_URL + RUN_ID).mock(
        return_value=httpx.Response(200, json=_status(RUN_ID, [("study", True)]))
    )
    attempts = {"n": 0}

    def respond(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(
                422, json={"detail": "option.series[0].datasetId: no such dataset"}
            )
        return httpx.Response(201, json=_bundle())

    respx.post(f"{BASE}/project-figures").mock(side_effect=respond)
    calls = {"n": 0}
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_scenarios")
        if calls["n"] == 2:
            return _call(
                "write_file", path=".pypsa-app/charts/fig-result.json", content="{}"
            )
        if calls["n"] in (3, 4):
            if calls["n"] == 4:
                seen["retry"] = str(messages[-1].parts[-1].content)
            return _call(
                "attach_figure",
                path=".pypsa-app/charts/fig-result.json",
                name="fig-result",
                title="Chart",
            )
        return _final(
            info,
            "ResultsBrief",
            {
                "run_id": RUN_ID,
                "primary_scenario": "study",
                "figures": [
                    {"anchor": "fig-result", "figure_id": CHART_ID, "caption": ""}
                ],
                "plain_summary": "Done.",
            },
        )

    with results_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_results_analyst(deps, run_id=RUN_ID, usage=RunUsage())

    assert isinstance(outcome, ResultsBrief)
    assert attempts["n"] == 2
    assert "no such dataset" in seen["retry"]


async def test_an_empty_run_id_fails_without_a_model(deps: TurnDeps) -> None:
    outcome = await run_results_analyst(deps, run_id="", usage=RunUsage())

    assert isinstance(outcome, ResultsFailure)


def _prompt_capture(seen: dict[str, str]):
    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        seen["prompt"] = str(messages[0].parts[-1].content)
        return _final(info, "ResultsFailure", {"error": "scripted"})

    return FunctionModel(model_fn)


@respx.mock
async def test_the_request_and_the_specs_frame_the_analyst(deps: TurnDeps) -> None:
    _mock_specs()
    seen: dict[str, str] = {}

    with results_agent.override(model=_prompt_capture(seen)):
        await run_results_analyst(
            deps,
            run_id=RUN_ID,
            request="battery cycling over the year",
            usage=RunUsage(),
        )

    prompt = seen["prompt"]
    assert "Request: battery cycling over the year" in prompt
    assert f"Settled set: run {RUN_ID}" in prompt
    assert "Primary scenario: the reference" in prompt
    assert SPECS_HEADING in prompt
    assert "extraction: optimised offshore wind capacity by scenario" in prompt
    assert "carriers: ['offwind-ac', 'offwind-dc']" in prompt
    assert "no specs" not in prompt


@respx.mock
async def test_an_unreadable_specs_leaves_the_framing_out(deps: TurnDeps) -> None:
    _mock_specs(404)
    seen: dict[str, str] = {}

    with results_agent.override(model=_prompt_capture(seen)):
        await run_results_analyst(deps, run_id=RUN_ID, usage=RunUsage())

    assert SPECS_HEADING in seen["prompt"]
    assert "no specs readable" in seen["prompt"]


async def test_a_session_without_a_project_gets_no_specs(deps: TurnDeps) -> None:
    deps.project = None
    seen: dict[str, str] = {}

    with results_agent.override(model=_prompt_capture(seen)):
        await run_results_analyst(deps, run_id=RUN_ID, usage=RunUsage())

    assert "no specs readable" in seen["prompt"]


def test_the_analyst_is_registered_for_the_context_tab() -> None:
    spec = SUBAGENTS["results_analyst"]

    assert spec.agent is results_agent
    assert spec.source == "src/agent/context/agents/results_analyst.md"
    assert "fig-dispatch-weeks" in spec.instructions
    # The chart contract rides with the instructions.
    assert "figure.json" in RESULTS_INSTRUCTIONS
    assert "datasetId" in RESULTS_INSTRUCTIONS


def test_the_energy_flows_recipe_names_its_statistics_and_the_upstream_walk() -> None:
    recipe = RESULTS_INSTRUCTIONS.replace("\n   ", " ")
    assert 'energy_balance(groupby=["bus_carrier", "carrier"])' in recipe
    assert 'n.statistics.curtailment(groupby="carrier")' in RESULTS_INSTRUCTIONS
    assert "walks upstream through the links" in RESULTS_INSTRUCTIONS
    assert '"<store> charging"' in RESULTS_INSTRUCTIONS


def _mock_draw() -> respx.Route:
    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["kind"] == "sankey":
            return httpx.Response(
                422,
                json={"detail": "the flows form a cycle (a -> b -> a); a sankey ..."},
            )
        return httpx.Response(
            201,
            json=_bundle(
                title=body["title"],
                anchor=body["name"],
                caption=body["caption"],
                kind=body["kind"],
            ),
        )

    return respx.post(f"{BASE}/project-figures/draw").mock(side_effect=respond)


@respx.mock
async def test_draw_figure_posts_the_numbers_and_announces_the_chip(
    deps: TurnDeps,
) -> None:
    _mock_specs()
    respx.get(RUNS_URL + RUN_ID).mock(
        return_value=httpx.Response(200, json=_status(RUN_ID, [("study", True)]))
    )
    draw = _mock_draw()
    calls = {"n": 0}
    seen: dict[str, object] = {}
    data = {
        "categories": ["onwind", "solar"],
        "series": [{"name": "study", "data": [91.2, 40.0]}],
        "unit": "GW",
    }

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        calls["n"] += 1
        if calls["n"] == 1:
            return _call("get_scenarios")
        if calls["n"] == 2:
            return _call(
                "draw_figure",
                kind="grouped_bars",
                data=data,
                name="fig-result",
                title="Optimised capacity",
                caption="Optimised capacity of the study.",
            )
        if calls["n"] == 3:
            seen["draw"] = _last_part(messages, "draw_figure", ToolReturnPart).content
            return _call(
                "draw_figure",
                kind="sankey",
                data={"links": []},
                name="fig-energy-flows",
                title="Energy flows",
                caption="Energy balance.",
            )
        seen["retry"] = _last_part(messages, "draw_figure", RetryPromptPart)
        return _final(
            info,
            "ResultsBrief",
            {
                "run_id": RUN_ID,
                "primary_scenario": "study",
                "scenarios": ["study"],
                "figures": [
                    {
                        "anchor": "fig-result",
                        "figure_id": seen["draw"]["figure_id"],
                        "caption": seen["draw"]["caption"],
                    }
                ],
                "headline_numbers": {"onwind_gw": 91.2},
                "gaps": ["fig-energy-flows: refused twice"],
                "plain_summary": "Wind carries the study.",
            },
        )

    with results_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_results_analyst(
            deps, run_id=RUN_ID, usage=RunUsage(), parent_id="analyse-2"
        )

    assert isinstance(outcome, ResultsBrief)
    assert outcome.figures[0].figure_id == CHART_ID
    # The first draw posted the kind, the numbers and the anchor as JSON.
    first = json.loads(draw.calls[0].request.content)
    assert first["kind"] == "grouped_bars"
    assert first["data"] == data
    assert first["name"] == "fig-result"
    assert first["title"] == "Optimised capacity"
    assert "figure_id" not in first
    # The refused draw reached the model as a retry carrying the reason.
    assert "cycle" in str(seen["retry"].content)
    chips = [d for n, d in _drain(deps) if n == "custom-figure"]
    assert [d["figure_id"] for d in chips] == [CHART_ID]
    assert chips[0]["anchor"] == "fig-result"
    assert chips[0]["directive"] == DIRECTIVE


def test_the_analyst_instructions_name_the_draw_kinds() -> None:
    for kind in (
        "grouped_bars",
        "capacity_map",
        "sankey",
        "energy_balance",
        "emission_pathways",
        "duration_curves",
        "time_series",
        "cost_breakdown",
        "cost_treemap",
    ):
        assert kind in RESULTS_INSTRUCTIONS
    assert "n.buses_t.marginal_price" in RESULTS_INSTRUCTIONS
    assert 'n.statistics.capex(groupby="carrier")' in RESULTS_INSTRUCTIONS
    assert "bn EUR/a" in RESULTS_INSTRUCTIONS
    assert "regions_file" in RESULTS_INSTRUCTIONS
    assert "never by nice name" in RESULTS_INSTRUCTIONS
    assert "extraction quantity" in RESULTS_INSTRUCTIONS
