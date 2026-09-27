"""Plot tools: list_plots and render_plot, over the same back channel the
report page's own plot component draws from."""

import json
from pathlib import Path

import httpx
import pytest
import respx
from pydantic_ai import ModelRetry

from agent.plot_tools import list_plots_impl, render_plot_impl
from agent.schemas import ProjectDirInfo
from agent.tools import TurnDeps
from tests.helpers.agent import tool_names

PLOT_KINDS_BACKCHANNEL = "http://app:8000/api/v1/agent/plots/kinds"
PLOT_RENDER_BACKCHANNEL = "http://app:8000/api/v1/agent/plots/render"

PROJECT_ID = "11111111-1111-1111-1111-111111111111"
NETWORK_ID = "22222222-3333-4444-5555-666666666666"


@pytest.fixture
def project(tmp_path: Path) -> ProjectDirInfo:
    workdir = tmp_path / "projects" / PROJECT_ID
    workdir.mkdir(parents=True)
    return ProjectDirInfo(
        project_id=PROJECT_ID, workflow_url="http://repo", workdir=str(workdir)
    )


@pytest.fixture
async def deps(project: ProjectDirInfo):
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            # The study skill in effect: the plot tools are the study's.
            skills=frozenset({"study"}),
            project=project,
        )


def _kinds_body() -> dict:
    return {
        "kinds": [
            {
                "name": "capacity_mix",
                "title": "Capacity mix",
                "needs_results": True,
                "chart_types": ["bar"],
                "default_chart": "bar",
                "params": [],
                "frame_defaults": {
                    "title": "Capacity mix",
                    "subtitle": None,
                    "unit": None,
                },
            }
        ]
    }


@respx.mock
async def test_list_plots_returns_the_registry(deps: TurnDeps) -> None:
    route = respx.get(PLOT_KINDS_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json=_kinds_body())
    )

    result = await list_plots_impl(deps)

    assert route.called
    assert result == _kinds_body()


@respx.mock
async def test_list_plots_transport_error_is_model_retry(deps: TurnDeps) -> None:
    respx.get(PLOT_KINDS_BACKCHANNEL).mock(side_effect=httpx.ConnectError("boom"))

    with pytest.raises(ModelRetry, match="Could not list plot kinds"):
        await list_plots_impl(deps)


@respx.mock
async def test_render_plot_posts_kind_network_and_params(deps: TurnDeps) -> None:
    directive = f'::plot{{kind="capacity_mix" network={NETWORK_ID}}}'
    route = respx.post(PLOT_RENDER_BACKCHANNEL).mock(
        return_value=httpx.Response(
            200,
            json={
                "kind": "capacity_mix",
                "network_id": NETWORK_ID,
                "chart": "bar",
                "params": {"step": "2030"},
                "option": {},
                "frame": {"columns": ["carrier", "p_nom"], "rows": [["wind", 10.0]]},
                "frame_defaults": {
                    "title": "Capacity mix",
                    "subtitle": None,
                    "unit": None,
                },
                "directive": directive,
            },
        )
    )

    result = await render_plot_impl(deps, "capacity_mix", NETWORK_ID, {"step": "2030"})

    assert route.called
    assert json.loads(route.calls[0].request.content) == {
        "kind": "capacity_mix",
        "network_id": NETWORK_ID,
        "params": {"step": "2030"},
    }
    assert result["directive"] == directive
    assert result["frame"]["rows"] == [["wind", 10.0]]


@respx.mock
async def test_render_plot_404_is_model_retry(deps: TurnDeps) -> None:
    respx.post(PLOT_RENDER_BACKCHANNEL).mock(
        return_value=httpx.Response(404, json={"detail": "Network not found"})
    )

    with pytest.raises(ModelRetry, match="Network not found"):
        await render_plot_impl(deps, "capacity_mix", NETWORK_ID)


@respx.mock
async def test_render_plot_422_is_model_retry_with_detail(deps: TurnDeps) -> None:
    respx.post(PLOT_RENDER_BACKCHANNEL).mock(
        return_value=httpx.Response(
            422, json={"detail": "unknown param 'bogus' for capacity_mix"}
        )
    )

    with pytest.raises(ModelRetry, match="unknown param"):
        await render_plot_impl(deps, "capacity_mix", NETWORK_ID, {"bogus": "1"})


async def test_plot_tools_visible_with_project(deps: TurnDeps) -> None:
    names = await tool_names(deps)

    assert {"list_plots", "render_plot"} <= names


async def test_plot_tools_hidden_without_project(deps: TurnDeps) -> None:
    deps.project = None

    names = await tool_names(deps)

    assert names & {"list_plots", "render_plot"} == set()
