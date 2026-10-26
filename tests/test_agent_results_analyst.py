"""The results analyst: finds the set's records, renders the charts, returns numbers.

The analyst's model is scripted; the run view, the network listing, the chart
render and the specs read are the stubbed services the tools call.
"""

import asyncio
import uuid
from pathlib import Path

import pytest
from pydantic_ai.messages import (
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RunUsage

from pypsa_app.backend.agent import chart_tools
from pypsa_app.backend.agent.artifact_tools import SPECS_HEADING
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.events import TurnEvent
from pypsa_app.backend.agent.nested_agents import SUBAGENTS
from pypsa_app.backend.agent.results_analyst import (
    RESULTS_INSTRUCTIONS,
    ResultsBrief,
    ResultsFailure,
    record_path_for,
    results_agent,
    run_results_analyst,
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
from pypsa_app.backend.services.agent import artifacts, turn_actions, workdir_actions
from pypsa_app.backend.services.agent.artifacts import ArtifactNotFoundError
from pypsa_app.backend.services.agent.results import (
    AgentNetworkListed,
    AgentRunStatusResponse,
)
from pypsa_app.backend.services.agent.turn_sink import NewPart
from runner.percall.models import ExecConfig
from tests.helpers.agent import deps_for, of
from tests.helpers.agent_services import Stub, stub_service

RUN_ID = "8a3a2e6e-0000-0000-0000-000000000000"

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


def _mock_specs(monkeypatch: pytest.MonkeyPatch, *, found: bool = True) -> Stub:
    if found:
        return stub_service(monkeypatch, artifacts, "read_artifact", returns=SPECS)
    return stub_service(
        monkeypatch, artifacts, "read_artifact", raises=ArtifactNotFoundError("no")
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
        "cancelling": False,
        "dispatched_by_session": True,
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


def _mock_status(
    monkeypatch: pytest.MonkeyPatch, scenarios: list[tuple[str, bool]]
) -> Stub:
    return stub_service(
        monkeypatch,
        turn_actions,
        "session_run_view",
        returns=AgentRunStatusResponse.model_validate(_status(RUN_ID, scenarios)),
    )


def _mock_listing(monkeypatch: pytest.MonkeyPatch, names: list[str]) -> Stub:
    """The records the app converted the run's network files into."""
    return stub_service(
        monkeypatch,
        workdir_actions,
        "list_networks",
        returns=[
            AgentNetworkListed(
                path=record_path_for(_network_path(name)),
                name=name,
                solved=True,
                run_id=uuid.UUID(RUN_ID),
            )
            for name in names
        ],
    )


def _rendered(request: ChartRenderRequest) -> ChartRenderResponse:
    networks = "[" + ", ".join(f'"{p}"' for p in request.networks) + "]"
    return ChartRenderResponse.model_construct(
        definition=ChartDefinition(
            source=request.source,
            form=request.form,
            query=request.query,
            networks=request.networks,
            facet=request.facet,
        ),
        spec={"option": {"series": []}},
        networks=[],
        directive=f"::chart{{source=\"{request.source}\" networks='{networks}'}}",
        title="Chart",
        lint=ChartLint(
            x=None,
            series=None,
            series_count=2,
            points=0,
            unit=None,
            notes=[],
            facet=request.facet,
            panels=1,
        ),
    )


def _mock_render(monkeypatch: pytest.MonkeyPatch, *, refuse: bool = False) -> Stub:
    stub = Stub()

    def render(*args: object, **kwargs: object) -> ChartRenderResponse:
        stub.calls.append((args, kwargs))
        if refuse:
            raise DomainError(
                "facet: add network to split the scenarios", status_code=422
            )
        request = args[1]
        assert isinstance(request, ChartRenderRequest)
        return _rendered(request)

    monkeypatch.setattr(chart_tools, "render_chart_response", render)
    return stub


@pytest.fixture
def deps(engine_db, tmp_path: Path) -> TurnDeps:
    deps = deps_for(
        engine_db,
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
    root = tmp_path / "projects" / str(deps.project_id)
    root.mkdir(parents=True)
    deps.project = ProjectDirInfo(
        project_id=str(deps.project_id), workdir=str(root), stage="post-oracle"
    )
    return deps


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


def _drain(deps: TurnDeps) -> list[TurnEvent]:
    assert deps.events is not None
    events = []
    while not deps.events.empty():
        events.append(deps.events.get_nowait())
    return events


def _chips(deps: TurnDeps) -> list[ChartPart]:
    """The chart chips the analyst's renders add to the message."""
    return [e.part for e in of(_drain(deps), NewPart) if isinstance(e.part, ChartPart)]


REFERENCE_RECORD = record_path_for(_network_path("reference"))
TIGHT_RECORD = record_path_for(_network_path("tight-cap"))


async def test_finds_the_records_charts_and_returns_the_brief(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_status(monkeypatch, [("reference", True), ("tight-cap", True)])
    _mock_listing(monkeypatch, ["reference", "tight-cap"])
    _mock_specs(monkeypatch)
    render = _mock_render(monkeypatch)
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
    posted = render.calls[0][0][1]
    assert posted.networks == [REFERENCE_RECORD, TIGHT_RECORD]
    assert posted.facet == "network"
    assert posted.project_id == deps.project_id
    assert outcome.figures[0].anchor == "fig-result"
    assert outcome.figures[0].directive.startswith('::chart{source="statistics"')
    chips = _chips(deps)
    assert [c.directive for c in chips] == [outcome.figures[0].directive]
    assert chips[0].project_id == deps.project_id
    assert "spec" not in chips[0].model_dump()


async def test_a_render_before_get_scenarios_is_refused(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_status(monkeypatch, [("reference", True)])
    _mock_listing(monkeypatch, ["reference"])
    _mock_specs(monkeypatch)
    render = _mock_render(monkeypatch)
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
    assert not render.called


async def test_a_record_outside_the_set_is_refused_locally(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_status(monkeypatch, [("reference", True)])
    _mock_listing(monkeypatch, ["reference"])
    _mock_specs(monkeypatch)
    render = _mock_render(monkeypatch)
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
    assert not render.called


async def test_a_refused_render_comes_back_as_an_error_to_fix(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_status(monkeypatch, [("reference", True), ("tight-cap", True)])
    _mock_listing(monkeypatch, ["reference", "tight-cap"])
    _mock_specs(monkeypatch)
    _mock_render(monkeypatch, refuse=True)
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
    assert _chips(deps) == []


async def test_a_scenario_without_a_record_is_reported(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_status(monkeypatch, [("reference", True), ("tight-cap", False)])
    _mock_listing(monkeypatch, [])
    _mock_specs(monkeypatch)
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


async def test_an_unreadable_run_is_reported_as_an_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "session_run_view",
        raises=DomainError("Run not found", status_code=404),
    )
    _mock_specs(monkeypatch)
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


async def test_an_empty_run_id_fails_without_a_model(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome = await run_results_analyst(deps, run_id="", usage=RunUsage())

    assert outcome == ResultsFailure(error="no run id given")


async def test_the_request_and_the_specs_frame_the_analyst(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_status(monkeypatch, [("reference", True)])
    _mock_specs(monkeypatch)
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


async def test_an_unreadable_specs_leaves_the_framing_out(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_status(monkeypatch, [("reference", True)])
    _mock_specs(monkeypatch, found=False)
    seen: dict[str, str] = {}

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        seen["prompt"] = messages[0].parts[0].content
        return _final(info, "ResultsFailure", {"error": "stop"})

    with results_agent.override(model=FunctionModel(model_fn)):
        await run_results_analyst(deps, run_id=RUN_ID, usage=RunUsage())

    tail = "no specs readable; chart optimised capacity and say so in gaps"
    assert seen["prompt"].endswith(f"{SPECS_HEADING}\n{tail}")


async def test_a_session_without_a_project_gets_no_specs(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    deps.project = None
    _mock_status(monkeypatch, [("reference", True)])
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
    assert (
        spec.source == "src/pypsa_app/backend/agent/context/agents/results_analyst.md"
    )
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
    assert "stacked_bar" in text
    assert "one stacked bar per" in text
    # a year at snapshot resolution is never an area: the window or the step
    assert '"window"' in text
    assert '"step": "W"' in text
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
