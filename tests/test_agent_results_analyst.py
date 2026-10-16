"""The results analyst: finds the set's records, renders the charts, returns numbers.

The analyst's model is scripted; the run status, the network listing, the
render route and the specs back-channel are stubbed by respx.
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
    record_path_for,
    results_agent,
    run_results_analyst,
)
from agent_contract.schemas import ExecConfig, ProjectDirInfo

PROJECT_ID = "11111111-1111-1111-1111-111111111111"
RUN_ID = "8a3a2e6e-0000-0000-0000-000000000000"
BASE = "http://app:8000/api/v1/agent"
RUNS_URL = f"{BASE}/runs/"
RENDER_URL = "http://app:8000/api/v1/charts/render"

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


# What the settlement found on the tight-cap case, as the route serves it.
TIGHT_FINDINGS = [
    {"level": "warn", "code": "scenario-no-effect", "msg": "solved like the reference"}
]


def _network_path(name: str) -> str:
    return f"results/{name}/networks/solved_2040.nc"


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
                "network_path": _network_path(name) if network else None,
                "verdict": "pass" if network else None,
                "findings": TIGHT_FINDINGS if name == "tight-cap" else [],
            }
            for name, network in scenarios
        ],
        "verdict": None,
        "failed_scenarios": [],
        "status_reason": None,
        "error": None,
        "failed_job": None,
    }


def _mock_status(scenarios: list[tuple[str, bool]]) -> respx.Route:
    return respx.get(f"{RUNS_URL}{RUN_ID}").mock(
        return_value=httpx.Response(200, json=_status(RUN_ID, scenarios))
    )


def _mock_listing(names: list[str]) -> respx.Route:
    """The records the app converted the run's network files into."""
    return respx.get(f"{BASE}/networks").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "path": record_path_for(_network_path(name)),
                    "name": name,
                    "state": "ready",
                    "solved": True,
                    "run_id": RUN_ID,
                }
                for name in names
            ],
        )
    )


def _rendered(body: dict) -> dict[str, object]:
    networks = json.dumps(body["networks"])
    return {
        "definition": {
            "source": body["source"],
            "form": body.get("form"),
            "query": body.get("query") or {},
            "networks": body["networks"],
            "facet": body.get("facet"),
        },
        "spec": {"option": {"series": []}},
        "networks": [{"id": p, "name": p} for p in body["networks"]],
        "directive": f"::chart{{source=\"{body['source']}\" networks='{networks}'}}",
        "title": "Chart",
        "lint": {"series_count": 2, "notes": [], "facet": body.get("facet")},
    }


def _mock_render(*, refuse: bool = False) -> respx.Route:
    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if refuse:
            return httpx.Response(
                422, json={"detail": "facet: add network to split the scenarios"}
            )
        return httpx.Response(200, json=_rendered(body))

    return respx.post(RENDER_URL).mock(side_effect=respond)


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


REFERENCE_RECORD = record_path_for(_network_path("reference"))
TIGHT_RECORD = record_path_for(_network_path("tight-cap"))


@respx.mock
async def test_finds_the_records_charts_and_returns_the_brief(
    deps: TurnDeps,
) -> None:
    _mock_status([("reference", True), ("tight-cap", True)])
    _mock_listing(["reference", "tight-cap"])
    _mock_specs()
    render = _mock_render()
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return _call("get_scenarios")
        if _last_part(messages, "create_chart", ToolReturnPart) is None:
            seen["scenarios"] = _last_part(
                messages, "get_scenarios", ToolReturnPart
            ).content
            return _call(
                "create_chart",
                source="statistics",
                form="bar",
                facet="network",
                networks=[REFERENCE_RECORD, TIGHT_RECORD],
                query={"metric": "optimal_capacity", "groupby": ["carrier"]},
                name="fig-result",
                title="Offshore wind by scenario",
                caption="reference and tight-cap: optimised capacity",
            )
        seen["render"] = _last_part(messages, "create_chart", ToolReturnPart).content
        rendered = seen["render"]
        return _final(
            info,
            "ResultsBrief",
            {
                "run_id": RUN_ID,
                "primary_scenario": "reference",
                "scenarios": ["reference", "tight-cap"],
                "figures": [
                    {
                        "anchor": "fig-result",
                        "directive": rendered["directive"],
                        "title": "Offshore wind by scenario",
                        "caption": "reference and tight-cap: optimised capacity",
                        "headline": "Offshore wind barely moves",
                        "gist": "91 GW against 95 GW",
                    }
                ],
                "headline_numbers": {"onwind_gw": {"reference": 91.2}},
                "gaps": [],
                "plain_summary": "Two cases, close together.",
            },
        )

    with results_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_results_analyst(
            deps, run_id=RUN_ID, primary="reference", usage=RunUsage()
        )

    assert isinstance(outcome, ResultsBrief)
    scenarios = seen["scenarios"]
    assert scenarios["primary"] == "reference"
    assert scenarios["reference"] == "reference"
    assert [s["record_path"] for s in scenarios["scenarios"]] == [
        REFERENCE_RECORD,
        TIGHT_RECORD,
    ]
    assert scenarios["scenarios"][1]["findings"] == [
        "scenario-no-effect: solved like the reference"
    ]
    assert scenarios["not_ready"] == []
    posted = json.loads(render.calls[0].request.content)
    assert posted["networks"] == [REFERENCE_RECORD, TIGHT_RECORD]
    assert posted["facet"] == "network"
    assert posted["project_id"] == PROJECT_ID
    assert outcome.figures[0].anchor == "fig-result"
    assert outcome.figures[0].directive.startswith('::chart{source="statistics"')
    chips = [d for n, d in _drain(deps) if n == "chart"]
    assert [d["anchor"] for d in chips] == ["fig-result"]
    assert chips[0]["directive"] == outcome.figures[0].directive
    assert chips[0]["project_id"] == PROJECT_ID
    assert "spec" not in chips[0]


@respx.mock
async def test_a_render_before_get_scenarios_is_refused(deps: TurnDeps) -> None:
    _mock_status([("reference", True)])
    _mock_listing(["reference"])
    _mock_specs()
    render = _mock_render()
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return _call(
                "create_chart",
                source="capacity_map",
                networks=[REFERENCE_RECORD],
                name="fig-capacity-map",
                title="Map",
            )
        seen["refusal"] = _last_part(messages, "create_chart", ToolReturnPart).content
        return _final(info, "ResultsFailure", {"error": "stop"})

    with results_agent.override(model=FunctionModel(model_fn)):
        await run_results_analyst(deps, run_id=RUN_ID, usage=RunUsage())

    assert seen["refusal"] == {
        "error": "Call get_scenarios first: the set's networks are not known."
    }
    assert not render.calls


@respx.mock
async def test_a_record_outside_the_set_is_refused_locally(deps: TurnDeps) -> None:
    _mock_status([("reference", True)])
    _mock_listing(["reference"])
    _mock_specs()
    render = _mock_render()
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return _call("get_scenarios")
        if _last_part(messages, "create_chart", ToolReturnPart) is None:
            return _call(
                "create_chart",
                source="sankey",
                networks=["elsewhere.record"],
                name="fig-energy-flows",
                title="Flows",
            )
        seen["refusal"] = _last_part(messages, "create_chart", ToolReturnPart).content
        return _final(info, "ResultsFailure", {"error": "stop"})

    with results_agent.override(model=FunctionModel(model_fn)):
        await run_results_analyst(deps, run_id=RUN_ID, usage=RunUsage())

    assert seen["refusal"]["error"].startswith("elsewhere.record is not a ready record")
    assert not render.calls


@respx.mock
async def test_a_refused_render_comes_back_as_an_error_to_fix(
    deps: TurnDeps,
) -> None:
    _mock_status([("reference", True), ("tight-cap", True)])
    _mock_listing(["reference", "tight-cap"])
    _mock_specs()
    _mock_render(refuse=True)
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return _call("get_scenarios")
        if _last_part(messages, "create_chart", ToolReturnPart) is None:
            return _call(
                "create_chart",
                source="statistics",
                form="bar",
                networks=[REFERENCE_RECORD, TIGHT_RECORD],
                query={"metric": "optimal_capacity"},
                name="fig-result",
                title="Capacity",
            )
        seen["error"] = _last_part(messages, "create_chart", ToolReturnPart).content
        return _final(info, "ResultsFailure", {"error": "stop"})

    with results_agent.override(model=FunctionModel(model_fn)):
        await run_results_analyst(deps, run_id=RUN_ID, usage=RunUsage())

    assert seen["error"] == {"error": "facet: add network to split the scenarios"}
    assert [n for n, _ in _drain(deps) if n == "chart"] == []


@respx.mock
async def test_a_scenario_without_a_record_is_reported(deps: TurnDeps) -> None:
    _mock_status([("reference", True), ("tight-cap", False)])
    _mock_listing([])
    _mock_specs()
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return _call("get_scenarios")
        seen["scenarios"] = _last_part(
            messages, "get_scenarios", ToolReturnPart
        ).content
        return _final(info, "ResultsFailure", {"error": "no records"})

    with results_agent.override(model=FunctionModel(model_fn)):
        outcome = await run_results_analyst(deps, run_id=RUN_ID, usage=RunUsage())

    assert isinstance(outcome, ResultsFailure)
    assert seen["scenarios"]["not_ready"] == [
        f"reference: {REFERENCE_RECORD} is not a ready record yet",
        "tight-cap: no network yet",
    ]
    assert [s["record_path"] for s in seen["scenarios"]["scenarios"]] == [None, None]


@respx.mock
async def test_an_unreadable_run_is_reported_as_an_error(deps: TurnDeps) -> None:
    respx.get(f"{RUNS_URL}{RUN_ID}").mock(
        return_value=httpx.Response(404, json={"detail": "Run not found"})
    )
    _mock_specs()
    seen: dict[str, object] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return _call("get_scenarios")
        seen["scenarios"] = _last_part(
            messages, "get_scenarios", ToolReturnPart
        ).content
        return _final(info, "ResultsFailure", {"error": "gone"})

    with results_agent.override(model=FunctionModel(model_fn)):
        await run_results_analyst(deps, run_id=RUN_ID, usage=RunUsage())

    assert "error" in seen["scenarios"]
    assert RUN_ID in seen["scenarios"]["error"]


async def test_an_empty_run_id_fails_without_a_model(deps: TurnDeps) -> None:
    outcome = await run_results_analyst(deps, run_id="", usage=RunUsage())

    assert outcome == ResultsFailure(error="no run id given")


@respx.mock
async def test_the_request_and_the_specs_frame_the_analyst(deps: TurnDeps) -> None:
    _mock_status([("reference", True)])
    _mock_specs()
    seen: dict[str, str] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        seen["prompt"] = messages[0].parts[0].content
        return _final(info, "ResultsFailure", {"error": "stop"})

    with results_agent.override(model=FunctionModel(model_fn)):
        await run_results_analyst(
            deps,
            run_id=RUN_ID,
            primary="tight-cap",
            request="prices over a week",
            usage=RunUsage(),
        )

    prompt = seen["prompt"]
    assert prompt.startswith(
        f"Settled set: run {RUN_ID}, every scenario in one run\n"
        "Primary scenario: tight-cap\nRequest: prices over a week\n"
    )
    assert SPECS_HEADING in prompt
    assert "offshore wind" in prompt


@respx.mock
async def test_an_unreadable_specs_leaves_the_framing_out(deps: TurnDeps) -> None:
    _mock_status([("reference", True)])
    _mock_specs(HTTPStatus.NOT_FOUND)
    seen: dict[str, str] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        seen["prompt"] = messages[0].parts[0].content
        return _final(info, "ResultsFailure", {"error": "stop"})

    with results_agent.override(model=FunctionModel(model_fn)):
        await run_results_analyst(deps, run_id=RUN_ID, usage=RunUsage())

    tail = "no specs readable; chart optimised capacity and say so in gaps"
    assert seen["prompt"].endswith(f"{SPECS_HEADING}\n{tail}")


@respx.mock
async def test_a_session_without_a_project_gets_no_specs(deps: TurnDeps) -> None:
    deps.project = None
    _mock_status([("reference", True)])
    seen: dict[str, str] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        seen["prompt"] = messages[0].parts[0].content
        return _final(info, "ResultsFailure", {"error": "stop"})

    with results_agent.override(model=FunctionModel(model_fn)):
        await run_results_analyst(deps, run_id=RUN_ID, usage=RunUsage())

    assert "no specs readable" in seen["prompt"]


def test_the_analyst_is_registered_for_the_context_tab() -> None:
    spec = SUBAGENTS["results_analyst"]

    assert spec.agent is results_agent
    assert spec.instructions == RESULTS_INSTRUCTIONS
    assert spec.source == "src/agent/context/agents/results_analyst.md"
    assert "figure.json" not in RESULTS_INSTRUCTIONS
    assert "run_python" not in RESULTS_INSTRUCTIONS


def test_the_instructions_name_the_anchors_and_their_sources() -> None:
    text = RESULTS_INSTRUCTIONS
    for anchor in [
        "fig-result",
        "fig-capacity-map",
        "fig-energy-flows",
        "fig-dispatch-weeks",
        "fig-extra",
    ]:
        assert anchor in text
    assert 'facet "network"' in text
    assert "capacity_map" in text
    assert "sankey" in text
    assert "energy_balance" in text
    assert "create_chart" in text
    assert "network_statistics" in text
    assert "query_network" in text
    assert "draw_figure" not in text


def test_record_path_sits_next_to_the_network_file() -> None:
    assert record_path_for("results/a/networks/solved.nc") == (
        "results/a/networks/solved.record"
    )
