"""attach_figure: figure_id replace-in-place, 422 findings as a retry."""

import json
from pathlib import Path

import httpx
import pytest
import respx
from pydantic_ai import ModelRetry

from agent import tools
from agent.executor import LocalExecutor
from agent.figure_guide import FIGURE_GUIDE
from agent.interview import CONSULTANT
from agent.results_analyst import RESULTS_INSTRUCTIONS
from agent.schemas import ExecConfig, ProjectDirInfo
from agent.tools import TurnDeps
from tests.helpers.agent import tool_names

FIGURES_BACKCHANNEL = "http://app:8000/api/v1/agent/figures"

PROJECT_ID = "11111111-1111-1111-1111-111111111111"


@pytest.fixture
def exec_config() -> ExecConfig:
    return ExecConfig(
        python="python3",
        timeout=30,
        output_cap=4096,
        default_repo_url="http://repo",
        dryrun_timeout=300,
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
            exec_config=exec_config,
            project=project,
            executor=LocalExecutor(),
        )


def _project_path(deps: TurnDeps) -> Path:
    return Path(deps.project.workdir)


@respx.mock
async def test_attach_figure_posts_figure_id_when_given(deps: TurnDeps) -> None:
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

    result = await tools.attach_figure_impl(
        deps, "figure.json", "Chart", figure_id="1-chart.json"
    )

    assert route.called
    body = route.calls[0].request.read()
    assert b'name="figure_id"' in body
    assert b"1-chart.json" in body
    assert result["figure_id"] == "1-chart.json"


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

    result = await tools.show_assumptions_impl(deps, ["onwind"], [2030])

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
        await tools.show_assumptions_impl(deps, ["onwnd"], None)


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
    assert FIGURE_GUIDE not in CONSULTANT


def test_figure_guide_carves_sankey_out_of_the_dataset_recommendation() -> None:
    """Sankey's series reads nodes/links directly, not a dataset. The guide
    must not lump it in with the dataset-plus-encode shapes, and the no-row-
    data rule must be scoped to dataset-driven charts so it doesn't contradict
    the sankey exception."""
    assert "sankey" not in FIGURE_GUIDE.split("Sankey is the one exception")[0]
    assert "nodes and links" in FIGURE_GUIDE
    assert "For a dataset-driven chart, never put row data" in FIGURE_GUIDE
