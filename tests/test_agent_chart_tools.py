"""Chart tools: list_recipes and create_chart over the agent back channel."""

import json
from pathlib import Path

import httpx
import pytest
import respx

from agent import tools
from agent.chart_tools import create_chart_impl, list_recipes_impl
from agent.context import TREE
from agent.events import ref_event
from agent.tools import TurnDeps
from agent_contract.schemas import ProjectDirInfo
from tests.helpers.agent import run_context, tool_names
from tests.helpers.back_channel import refusal

RECIPES_URL = "http://app:8000/api/v1/agent/charts/recipes"
CHARTS_URL = "http://app:8000/api/v1/agent/charts"

CHART_GUIDE = TREE.render("chart-guide")
PROJECT_ID = "11111111-1111-1111-1111-111111111111"
NETWORK_ID = "22222222-3333-4444-5555-666666666666"
CHART_ID = "33333333-4444-5555-6666-777777777777"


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
            app_base_url="http://app:8000", turn_token="tok", http=http, project=project
        )


def _created() -> dict:
    return {
        "chart_id": CHART_ID,
        "directive": f'::chart{{id="{CHART_ID.replace("-", "")}"}}',
        "title": "Capacity",
        "lint": {
            "x": "carrier",
            "series": None,
            "series_count": 0,
            "points": 3,
            "unit": "GW",
            "notes": [],
        },
    }


@respx.mock
async def test_list_recipes_wraps_the_registry(deps: TurnDeps) -> None:
    infos = [
        {
            "name": "statistics",
            "description": "d",
            "max_networks": 8,
            "params_schema": {"type": "object"},
        }
    ]
    route = respx.get(RECIPES_URL).mock(return_value=httpx.Response(200, json=infos))

    assert await list_recipes_impl(deps) == {"recipes": infos}
    assert route.called


@respx.mock
async def test_list_recipes_transport_error_is_error_result(deps: TurnDeps) -> None:
    respx.get(RECIPES_URL).mock(side_effect=httpx.ConnectError("boom"))

    result = await list_recipes_impl(deps)

    assert result == {"error": "GET /agent/charts/recipes failed: boom"}


@respx.mock
async def test_create_chart_posts_recipe_networks_and_params(deps: TurnDeps) -> None:
    route = respx.post(CHARTS_URL).mock(
        return_value=httpx.Response(201, json=_created())
    )
    params = {"metric": "optimal_capacity", "kind": "bar"}

    result = await create_chart_impl(deps, "statistics", [NETWORK_ID], params)

    assert json.loads(route.calls[0].request.content) == {
        "recipe": "statistics",
        "networks": [NETWORK_ID],
        "params": params,
    }
    assert result["directive"] == _created()["directive"]
    assert result["title"] == "Capacity"
    assert result["lint"]["unit"] == "GW"
    assert result["project_id"] == PROJECT_ID


@respx.mock
async def test_create_chart_refusal_is_a_tool_error(deps: TurnDeps) -> None:
    detail = (
        "capacity_factor cannot be summed across components; "
        "filter components down to one, or set groupby=false"
    )
    respx.post(CHARTS_URL).mock(return_value=refusal(422, detail))

    result = await create_chart_impl(deps, "statistics", [NETWORK_ID], {})

    assert result == {"error": detail}


@respx.mock
async def test_create_chart_result_fires_a_chart_event(deps: TurnDeps) -> None:
    respx.post(CHARTS_URL).mock(return_value=httpx.Response(201, json=_created()))
    result = await create_chart_impl(deps, "statistics", [NETWORK_ID], {})

    assert ref_event("create_chart", result) == ("chart", result)
    assert ref_event("create_chart", {"error": "x"}) is None


async def test_chart_tools_visible_with_project(deps: TurnDeps) -> None:
    assert {"list_recipes", "create_chart"} <= await tool_names(deps)


async def test_chart_tools_hidden_without_project(deps: TurnDeps) -> None:
    deps.project = None

    assert await tool_names(deps) & {"list_recipes", "create_chart"} == set()


async def test_instructions_contain_the_chart_guide(deps: TurnDeps) -> None:
    instructions = tools.project_instructions(run_context(deps))

    assert CHART_GUIDE in instructions


def test_chart_guide_states_the_encoding_rule_and_its_remedies() -> None:
    assert "kind:" in CHART_GUIDE
    for kind in ("bar", "stacked_bar", "line", "area"):
        assert kind in CHART_GUIDE
    assert "duration_curve" in CHART_GUIDE
    assert "heatmap" in CHART_GUIDE
    assert "bus_carrier" in CHART_GUIDE
    assert "set groupby to false" in " ".join(CHART_GUIDE.split())
    assert "component is not a valid groupby value" in " ".join(CHART_GUIDE.split())
    assert "add component to groupby" not in CHART_GUIDE


async def test_chart_guide_present_without_exec_config(deps: TurnDeps) -> None:
    deps.exec_config = None

    instructions = tools.project_instructions(run_context(deps))

    assert CHART_GUIDE in instructions


async def test_chart_guide_absent_without_project(deps: TurnDeps) -> None:
    deps.project = None

    instructions = tools.project_instructions(run_context(deps))

    assert CHART_GUIDE not in instructions
