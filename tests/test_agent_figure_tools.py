"""attach_figure: figure_id replace-in-place, 422 findings as a retry."""

from pathlib import Path

import httpx
import pytest
import respx
from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RunUsage

from agent import tools
from agent.executor import LocalExecutor
from agent.figure_guide import FIGURE_GUIDE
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


def _run_context(deps: TurnDeps) -> RunContext[TurnDeps]:
    """A minimal RunContext for calling an @agent.instructions function directly."""
    return RunContext(deps=deps, model=TestModel(), usage=RunUsage())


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


async def test_toolset_no_longer_exposes_plot(deps: TurnDeps) -> None:
    names = await tool_names(deps)

    assert "plot" not in names
    assert "attach_figure" in names


async def test_instructions_contain_the_figure_guide(deps: TurnDeps) -> None:
    """The figure guide reaches an exec turn's instructions regardless of
    the study skill, since attach_figure is visible whenever exec is on."""
    instructions = tools.project_instructions(_run_context(deps))

    assert FIGURE_GUIDE in instructions


def test_figure_guide_carves_sankey_out_of_the_dataset_recommendation() -> None:
    """Sankey's series reads nodes/links directly, not a dataset. The guide
    must not lump it in with the dataset-plus-encode shapes, and the no-row-
    data rule must be scoped to dataset-driven charts so it doesn't contradict
    the sankey exception."""
    assert "sankey" not in FIGURE_GUIDE.split("Sankey is the one exception")[0]
    assert "nodes and links" in FIGURE_GUIDE
    assert "For a dataset-driven chart, never put row data" in FIGURE_GUIDE
