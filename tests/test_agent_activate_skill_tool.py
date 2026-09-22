"""activate_skill: the back-channel tool the model calls after the user
confirms they want a guided skill. No prepare gate, since the whole point
is moving a light-mode session into one.
"""

import json

import httpx
import pytest
import respx

from agent import workdir
from agent.deps import TurnDeps
from tests.helpers.agent import tool_names

ACTIVATE_SKILL_BACKCHANNEL = "http://app:8000/api/v1/agent/activate-skill"


@pytest.fixture
async def deps():
    async with httpx.AsyncClient() as http:
        yield TurnDeps(app_base_url="http://app:8000", turn_token="tok", http=http)


async def test_activate_skill_tool_available_without_project_or_skill(
    deps: TurnDeps,
) -> None:
    """Unlike create_workspace/list_workflow_configs/run_config, this reaches
    the back channel with no project dependency, so it is never hidden."""
    assert "activate_skill" in await tool_names(deps)


@respx.mock
async def test_activate_skill_impl_posts_and_returns_active_skill(
    deps: TurnDeps,
) -> None:
    route = respx.post(ACTIVATE_SKILL_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json={"active_skill": "study"})
    )

    result = await workdir.activate_skill_impl(deps, "study")

    assert route.called
    assert json.loads(route.calls[0].request.content) == {"skill": "study"}
    assert result == {"active_skill": "study"}


@respx.mock
async def test_activate_skill_impl_surfaces_unknown_skill_error(
    deps: TurnDeps,
) -> None:
    respx.post(ACTIVATE_SKILL_BACKCHANNEL).mock(
        return_value=httpx.Response(422, json={"detail": "Unknown skill: 'nope'"})
    )

    result = await workdir.activate_skill_impl(deps, "nope")

    assert result == {"error": "Unknown skill: 'nope'"}


@respx.mock
async def test_activate_skill_impl_surfaces_transport_error(deps: TurnDeps) -> None:
    respx.post(ACTIVATE_SKILL_BACKCHANNEL).mock(side_effect=httpx.ConnectError("boom"))

    result = await workdir.activate_skill_impl(deps, "study")

    assert "error" in result
