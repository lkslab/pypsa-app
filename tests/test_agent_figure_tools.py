"""attach_figure (a static image to the chat), attach_chart_impl (a
figure.json as a project figure bundle, create or replace in place), and 422
findings as a retry."""

import json
from pathlib import Path

import httpx
import pytest
import respx
from pydantic_ai import ModelRetry
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RunUsage

from agent import tools
from agent.assumptions_planner import planner_agent, show_assumptions_planned
from agent.context import TREE
from agent.executor import LocalExecutor
from agent.figure_tools import attach_chart_impl, attach_figure_impl
from agent.prompt import agent_text
from agent.results_analyst import RESULTS_INSTRUCTIONS
from agent.schemas import ExecConfig, ProjectDirInfo
from agent.tools import TurnDeps
from agent.workdir import show_assumptions_impl
from tests.helpers.agent import tool_names

FIGURES_BACKCHANNEL = "http://app:8000/api/v1/agent/figures"
BUNDLES_BACKCHANNEL = "http://app:8000/api/v1/agent/project-figures"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"
BUNDLE_ID = "0123456789abcdef0123456789abcdef"
BUNDLE = {
    "figure_id": BUNDLE_ID,
    "project_id": PROJECT_ID,
    "title": "Chart",
    "directive": f'::figure{{id="{BUNDLE_ID}"}}',
}

FIGURE_GUIDE = TREE.render("figure-guide")


@pytest.fixture
def exec_config() -> ExecConfig:
    return ExecConfig(
        python="python3",
        timeout=30,
        output_cap=4096,
        default_repo_url="http://repo",
        dryrun_timeout=300,
        report_run_timeout=600,
    )


@pytest.fixture
def project(tmp_path: Path) -> ProjectDirInfo:
    workdir = tmp_path / "projects" / PROJECT_ID
    workdir.mkdir(parents=True)
    return ProjectDirInfo(
        project_id=PROJECT_ID, workflow_url="http://repo", workdir=str(workdir)
    )


@pytest.fixture
async def deps(exec_config: ExecConfig, project: ProjectDirInfo):
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            # The study skill in effect: these are the study's tools.
            skills=frozenset({"study"}),
            exec_config=exec_config,
            project=project,
            executor=LocalExecutor(),
        )


def _project_path(deps: TurnDeps) -> Path:
    return Path(deps.project.workdir)


@respx.mock
async def test_attach_chart_posts_a_scriptless_bundle_under_its_anchor(
    deps: TurnDeps,
) -> None:
    path = _project_path(deps)
    (path / "figure.json").write_bytes(b'{"version": 1}')
    route = respx.post(BUNDLES_BACKCHANNEL).mock(
        return_value=httpx.Response(201, json=BUNDLE)
    )

    result = await attach_chart_impl(
        deps, "figure.json", "fig-result", "Chart", "one line"
    )

    assert route.called
    body = route.calls[0].request.read()
    assert b'name="script"\r\n\r\n\r\n' in body
    meta_json = body.split(b'name="meta"\r\n\r\n')[1].split(b"\r\n")[0]
    assert json.loads(meta_json) == {
        "title": "Chart",
        "caption": "one line",
        "anchor": "fig-result",
    }
    assert result == BUNDLE


@respx.mock
async def test_attach_chart_with_a_figure_id_replaces_the_bundle_in_place(
    deps: TurnDeps,
) -> None:
    path = _project_path(deps)
    (path / "figure.json").write_bytes(b'{"version": 1}')
    create = respx.post(BUNDLES_BACKCHANNEL).mock(
        return_value=httpx.Response(201, json=BUNDLE)
    )
    replace = respx.put(f"{BUNDLES_BACKCHANNEL}/{BUNDLE_ID}").mock(
        return_value=httpx.Response(200, json=BUNDLE)
    )

    result = await attach_chart_impl(
        deps, "figure.json", "fig-result", "Chart", figure_id=BUNDLE_ID
    )

    assert not create.called
    assert replace.called
    assert result["figure_id"] == BUNDLE_ID


async def test_attach_chart_refuses_a_non_json_path(deps: TurnDeps) -> None:
    path = _project_path(deps)
    (path / "chart.png").write_bytes(b"png")

    with pytest.raises(ModelRetry, match="attach_figure"):
        await attach_chart_impl(deps, "chart.png", "fig-result", "Chart")


@respx.mock
async def test_attach_figure_omits_figure_id_when_not_given(deps: TurnDeps) -> None:
    path = _project_path(deps)
    (path / "figure.json").write_bytes(b'{"version": 1}')
    route = respx.post(FIGURES_BACKCHANNEL).mock(
        return_value=httpx.Response(
            201,
            json={
                "figure_id": "1-chart.json",
                "name": "Chart",
                "caption": "",
                "media_type": "application/json",
            },
        )
    )

    await tools.attach_figure_impl(deps, "figure.json", "Chart")

    body = route.calls[0].request.read()
    assert b'name="figure_id"' not in body


async def test_attach_figure_refuses_a_symlink_outside_the_project(
    deps: TurnDeps, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"secret")
    (_project_path(deps) / "chart.png").symlink_to(outside)

    with pytest.raises(ModelRetry):
        await attach_figure_impl(deps, "chart.png", "Chart")


async def test_attach_figure_refuses_a_symlink_planted_at_the_resolved_path(
    deps: TurnDeps, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A symlink swapped in after the path check must be refused by the
    open itself, not read through."""
    import agent.figure_tools as figure_tools_module

    outside = tmp_path / "outside.png"
    outside.write_bytes(b"secret")
    root = _project_path(deps)
    (root / "chart.png").symlink_to(outside)
    monkeypatch.setattr(figure_tools_module, "_safe_path", lambda _root, p: root / p)

    with pytest.raises(ModelRetry, match="Could not read"):
        await attach_figure_impl(deps, "chart.png", "Chart")


@respx.mock
async def test_attach_figure_422_raises_model_retry_with_findings(
    deps: TurnDeps,
) -> None:
    path = _project_path(deps)
    (path / "figure.json").write_bytes(b'{"version": 1}')
    findings = (
        "option.tooltip.valueFormatter: functions are not allowed, "
        "use tooltip.formatter with a template string instead"
    )
    respx.post(FIGURES_BACKCHANNEL).mock(
        return_value=httpx.Response(422, json={"detail": findings})
    )

    with pytest.raises(ModelRetry, match="valueFormatter"):
        await tools.attach_figure_impl(deps, "figure.json", "Chart")


@respx.mock
async def test_show_assumptions_posts_json_and_returns_the_reference(
    deps: TurnDeps,
) -> None:
    route = respx.post(f"{FIGURES_BACKCHANNEL}/assumptions").mock(
        return_value=httpx.Response(
            201,
            json={
                "figure_id": "bbbb2222.json",
                "name": "fig-assumptions",
                "caption": "c",
                "media_type": "application/json",
                "source": "technology-data v0.15.0 (archive)",
                "horizons": [2030],
                "technologies": ["onwind"],
                "numbers": {"2030": {"onwind": {"capex_eur_per_kw": 1383.3}}},
            },
        )
    )

    result = await show_assumptions_impl(deps, ["onwind"], [2030])

    assert json.loads(route.calls.last.request.content) == {
        "technologies": ["onwind"],
        "horizons": [2030],
    }
    assert result["figure_id"] == "bbbb2222.json"
    assert result["numbers"]["2030"]["onwind"]["capex_eur_per_kw"] == 1383.3


@respx.mock
async def test_show_assumptions_refusal_is_a_retry(deps: TurnDeps) -> None:
    respx.post(f"{FIGURES_BACKCHANNEL}/assumptions").mock(
        return_value=httpx.Response(
            422, json={"detail": "Unknown technologies: 'onwnd'"}
        )
    )

    with pytest.raises(ModelRetry, match="onwnd"):
        await show_assumptions_impl(deps, ["onwnd"], None)


async def test_show_assumptions_is_available_from_scoping_attach_figure_is_not(
    deps: TurnDeps,
) -> None:
    deps.project.stage = "scoping"
    names = await tool_names(deps)

    assert "show_assumptions" in names
    assert "attach_figure" not in names


async def test_toolset_no_longer_exposes_plot(deps: TurnDeps) -> None:
    """The consultant attaches a figure only once a run has settled; the
    charts themselves come from the results analyst."""
    names = await tool_names(deps)
    assert "plot" not in names
    assert "attach_figure" not in names

    assert deps.project is not None
    deps.project = deps.project.model_copy(update={"stage": "post-oracle"})
    settled = await tool_names(deps)
    assert "attach_figure" in settled
    assert "analyse_results" in settled


async def test_the_figure_guide_rides_with_the_analyst_not_the_consultant() -> None:
    """The consultant never authors a chart, so the ECharts contract is the
    analyst's instruction text, not part of every turn's."""
    assert FIGURE_GUIDE in RESULTS_INSTRUCTIONS
    assert FIGURE_GUIDE not in agent_text()


def test_figure_guide_carves_sankey_out_of_the_dataset_recommendation() -> None:
    """Sankey's series reads nodes/links directly, not a dataset. The guide
    must not lump it in with the dataset-plus-encode shapes, and the no-row-
    data rule must be scoped to dataset-driven charts so it doesn't contradict
    the sankey exception."""
    assert "sankey" not in FIGURE_GUIDE.split("Sankey is the one exception")[0]
    assert "nodes and links" in FIGURE_GUIDE
    assert "For a dataset-driven chart, never put row data" in FIGURE_GUIDE


# --- show_assumptions with the planner ------------------------------------------

ASSUMPTIONS = f"{FIGURES_BACKCHANNEL}/assumptions"
CATALOGUE_ROUTE = f"{ASSUMPTIONS}/catalogue"
ARTIFACTS_BACKCHANNEL = "http://app:8000/api/v1/agent/artifacts"
DRAWN = {
    "figure_id": "bbbb2222.json",
    "name": "fig-assumptions",
    "caption": "c",
    "media_type": "application/json",
    "source": "technology-data v0.15.0 (archive)",
    "horizons": [2030],
    "technologies": ["onwind"],
    "numbers": {"2030": {"onwind": {"capex_eur_per_kw": 1383.3}}},
    "plan": {"technologies": ["onwind"], "groups": [], "plain_summary": ""},
    "notes": [],
}
CATALOGUE = {
    "horizons": [2030],
    "source": "technology-data v0.15.0 (archive)",
    "default_plan": {
        "technologies": ["onwind"],
        "groups": [{"label": "Power", "technologies": ["onwind"]}],
        "efficiency_kinds": {},
        "side_products": {},
        "plain_summary": "",
    },
    "catalogue": [
        {
            "id": "onwind",
            "investment_unit": "EUR/kW",
            "provides": ["investment"],
            "side_products": [],
            "source": "DEA",
        }
    ],
}


def _planner_model(outcome: dict, kind: str = "AssumptionsPlan") -> FunctionModel:
    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        tool_name = next(t.name for t in info.output_tools if t.name.endswith(kind))
        return ModelResponse(parts=[ToolCallPart(tool_name=tool_name, args=outcome)])

    return FunctionModel(model_fn)


def _mock_draw() -> respx.Route:
    respx.get(f"{ARTIFACTS_BACKCHANNEL}/specs.yaml").mock(
        return_value=httpx.Response(404, json={"detail": "no specs"})
    )
    return respx.post(ASSUMPTIONS).mock(return_value=httpx.Response(201, json=DRAWN))


@respx.mock
async def test_show_assumptions_posts_the_plan_when_the_planner_succeeds(
    deps: TurnDeps,
) -> None:
    deps.model = TestModel()
    catalogue = respx.get(CATALOGUE_ROUTE).mock(
        return_value=httpx.Response(200, json=CATALOGUE)
    )
    draw = _mock_draw()
    planned = {
        "technologies": ["onwind"],
        "groups": [{"label": "Wind", "technologies": ["onwind"]}],
        "plain_summary": "Wind only.",
        "rationale": "the question is about wind",
    }

    with planner_agent.override(model=_planner_model(planned)):
        result = await show_assumptions_planned(
            deps, None, [2030], usage=RunUsage(), parent_id="t1"
        )

    assert catalogue.calls.last.request.url.params.get_list("horizons") == ["2030"]
    body = json.loads(draw.calls.last.request.content)
    assert body["technologies"] is None
    assert body["plan"] == {
        "technologies": ["onwind"],
        "groups": [{"label": "Wind", "technologies": ["onwind"]}],
        "efficiency_kinds": {},
        "side_products": {},
        "plain_summary": "Wind only.",
    }
    assert result["figure_id"] == "bbbb2222.json"
    assert result["planner"] == {
        "status": "planned",
        "summary": "Wind only.",
        "rationale": "the question is about wind",
    }


@respx.mock
async def test_show_assumptions_skips_the_planner_for_explicit_technologies(
    deps: TurnDeps,
) -> None:
    deps.model = TestModel()
    catalogue = respx.get(CATALOGUE_ROUTE).mock(
        return_value=httpx.Response(200, json=CATALOGUE)
    )
    draw = _mock_draw()

    result = await show_assumptions_planned(
        deps, ["onwind"], None, usage=RunUsage(), parent_id="t1"
    )

    assert not catalogue.called
    assert "plan" not in json.loads(draw.calls.last.request.content)
    assert result["planner"] == {
        "status": "skipped",
        "reason": "explicit technologies",
    }
    assert result["figure_id"] == "bbbb2222.json"


@respx.mock
async def test_show_assumptions_skips_the_planner_without_a_model(
    deps: TurnDeps,
) -> None:
    draw = _mock_draw()

    result = await show_assumptions_planned(
        deps, None, None, usage=RunUsage(), parent_id="t1"
    )

    assert "plan" not in json.loads(draw.calls.last.request.content)
    assert result["planner"]["status"] == "skipped"


@respx.mock
async def test_show_assumptions_draws_the_default_when_the_planner_fails(
    deps: TurnDeps,
) -> None:
    deps.model = TestModel()
    respx.get(CATALOGUE_ROUTE).mock(return_value=httpx.Response(200, json=CATALOGUE))
    draw = _mock_draw()

    with planner_agent.override(
        model=_planner_model({"error": "nothing to plan"}, "PlanFailure")
    ):
        result = await show_assumptions_planned(
            deps, None, None, usage=RunUsage(), parent_id="t1"
        )

    assert "plan" not in json.loads(draw.calls.last.request.content)
    assert result["planner"] == {"status": "failed", "error": "nothing to plan"}
    assert result["figure_id"] == "bbbb2222.json"


@respx.mock
async def test_show_assumptions_draws_the_default_when_the_catalogue_is_refused(
    deps: TurnDeps,
) -> None:
    deps.model = TestModel()
    respx.get(CATALOGUE_ROUTE).mock(
        return_value=httpx.Response(409, json={"detail": "no checkout yet"})
    )
    draw = _mock_draw()

    result = await show_assumptions_planned(
        deps, None, None, usage=RunUsage(), parent_id="t1"
    )

    assert "plan" not in json.loads(draw.calls.last.request.content)
    assert result["planner"] == {"status": "failed", "error": "no checkout yet"}
    assert result["figure_id"] == "bbbb2222.json"
