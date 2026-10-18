"""Chart tools: list_chart_sources and create_chart over the agent back channel."""

import json
from pathlib import Path

import httpx
import pytest
import respx

from agent_contract.schemas import ProjectDirInfo
from pypsa_app.backend.agent import tools
from pypsa_app.backend.agent.chart_tools import (
    create_chart_impl,
    list_chart_sources_impl,
)
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.events import ref_event
from pypsa_app.backend.agent.tools import TurnDeps
from tests.helpers.agent import run_context, tool_names
from tests.helpers.back_channel import refusal

SOURCES_URL = "http://app:8000/api/v1/charts/sources"
RENDER_URL = "http://app:8000/api/v1/charts/render"

CHART_GUIDE = TREE.render("chart-guide")
PROJECT_ID = "11111111-1111-1111-1111-111111111111"
NETWORK_ID = "22222222-3333-4444-5555-666666666666"
DIRECTIVE = (
    f'::chart{{source="statistics" networks=\'["{NETWORK_ID}"]\' '
    'query=\'{"metric":"optimal_capacity"}\'}'
)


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


def _rendered() -> dict:
    return {
        "definition": {
            "source": "statistics",
            "form": "bar",
            "query": {"metric": "optimal_capacity"},
            "networks": [NETWORK_ID],
        },
        "spec": {"option": {"series": []}},
        "networks": [{"id": NETWORK_ID, "name": "n"}],
        "directive": DIRECTIVE,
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
async def test_list_chart_sources_wraps_the_listing(deps: TurnDeps) -> None:
    infos = [
        {
            "name": "statistics",
            "description": "d",
            "forms": [
                {
                    "name": "bar",
                    "description": "f",
                    "max_networks": 8,
                    "needs_time": False,
                }
            ],
            "query_schema": {"type": "object"},
        }
    ]
    route = respx.get(SOURCES_URL).mock(return_value=httpx.Response(200, json=infos))

    assert await list_chart_sources_impl(deps) == {"sources": infos}
    assert route.called


@respx.mock
async def test_list_chart_sources_transport_error_is_error_result(
    deps: TurnDeps,
) -> None:
    respx.get(SOURCES_URL).mock(side_effect=httpx.ConnectError("boom"))

    result = await list_chart_sources_impl(deps)

    assert result == {"error": "GET /charts/sources failed: boom"}


@respx.mock
async def test_create_chart_posts_the_definition_and_drops_the_spec(
    deps: TurnDeps,
) -> None:
    route = respx.post(RENDER_URL).mock(
        return_value=httpx.Response(200, json=_rendered())
    )
    query = {"metric": "optimal_capacity"}

    result = await create_chart_impl(
        deps, "statistics", [NETWORK_ID], query, form="bar"
    )

    assert json.loads(route.calls[0].request.content) == {
        "project_id": PROJECT_ID,
        "source": "statistics",
        "form": "bar",
        "query": query,
        "networks": [NETWORK_ID],
        "facet": None,
    }
    assert "spec" not in result
    assert result["directive"] == DIRECTIVE
    assert result["definition"] == _rendered()["definition"]
    assert result["title"] == "Capacity"
    assert result["lint"]["unit"] == "GW"
    assert result["project_id"] == PROJECT_ID


@respx.mock
async def test_create_chart_posts_the_facet(deps: TurnDeps) -> None:
    route = respx.post(RENDER_URL).mock(
        return_value=httpx.Response(200, json=_rendered())
    )

    await create_chart_impl(
        deps, "statistics", [NETWORK_ID], {}, form="bar", facet="network"
    )

    assert json.loads(route.calls[0].request.content)["facet"] == "network"


@respx.mock
async def test_create_chart_facet_is_null_when_omitted(deps: TurnDeps) -> None:
    route = respx.post(RENDER_URL).mock(
        return_value=httpx.Response(200, json=_rendered())
    )

    await create_chart_impl(deps, "statistics", [NETWORK_ID])

    assert json.loads(route.calls[0].request.content)["facet"] is None


@respx.mock
async def test_create_chart_refusal_is_a_tool_error(deps: TurnDeps) -> None:
    detail = (
        "capacity_factor cannot be summed across components; "
        "filter components down to one, or set groupby=false"
    )
    respx.post(RENDER_URL).mock(return_value=refusal(422, detail))

    result = await create_chart_impl(deps, "statistics", [NETWORK_ID])

    assert result == {"error": detail}


@respx.mock
async def test_create_chart_result_fires_a_chart_event(deps: TurnDeps) -> None:
    respx.post(RENDER_URL).mock(return_value=httpx.Response(200, json=_rendered()))
    result = await create_chart_impl(deps, "statistics", [NETWORK_ID])

    assert ref_event("create_chart", result) == ("chart", result)
    assert result["definition"]["source"] == "statistics"
    assert ref_event("create_chart", {"error": "x"}) is None


async def test_chart_tools_visible_with_project(deps: TurnDeps) -> None:
    assert {"list_chart_sources", "create_chart"} <= await tool_names(deps)


async def test_chart_tools_hidden_without_project(deps: TurnDeps) -> None:
    deps.project = None

    assert await tool_names(deps) & {"list_chart_sources", "create_chart"} == set()


async def test_instructions_contain_the_chart_guide(deps: TurnDeps) -> None:
    instructions = tools.project_instructions(run_context(deps))

    assert CHART_GUIDE in instructions


def test_chart_guide_states_definitions_and_the_directive_contract() -> None:
    text = " ".join(CHART_GUIDE.split())
    assert "list_chart_sources" in text
    assert "query is the statistics source's query_schema" in text
    assert "directive is the full definition" in text
    assert "repairing a broken network path" in text


def test_chart_guide_states_the_encoding_rule_and_its_remedies() -> None:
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
