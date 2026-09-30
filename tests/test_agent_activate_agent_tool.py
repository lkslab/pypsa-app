"""Tests for activate_agent, the back-channel tool the model calls after the
user confirms they want a different agent. No prepare gate beyond the
always-on core toolset, since the whole point is moving a session into one.
"""

import json

import httpx
import pytest
import respx
from pydantic_ai import ModelRetry

from agent import tools
from agent.deps import TurnDeps
from tests.helpers.agent import tool_names
from tests.helpers.back_channel import refusal

ACTIVATE_AGENT_BACKCHANNEL = "http://app:8000/api/v1/agent/activate-agent"


@pytest.fixture
async def deps():
    async with httpx.AsyncClient() as http:
        yield TurnDeps(app_base_url="http://app:8000", turn_token="tok", http=http)


async def test_activate_agent_tool_available_without_project_or_active_agent(
    deps: TurnDeps,
) -> None:
    """Unlike clone_workflow/list_workflow_configs/run_config, this reaches
    the back channel with no project dependency, so it is never hidden."""
    assert "activate_agent" in await tool_names(deps)


@respx.mock
async def test_activate_agent_impl_posts_and_returns_active_agent(
    deps: TurnDeps,
) -> None:
    route = respx.post(ACTIVATE_AGENT_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json={"active_agent": "study"})
    )

    result = await tools.activate_agent_impl(deps, "study")

    assert route.called
    assert json.loads(route.calls[0].request.content) == {"agent": "study"}
    assert result == {"active_agent": "study"}


@respx.mock
async def test_activate_agent_impl_unknown_agent_is_model_retry(
    deps: TurnDeps,
) -> None:
    respx.post(ACTIVATE_AGENT_BACKCHANNEL).mock(
        return_value=refusal(422, "Unknown skill: 'nope'")
    )

    with pytest.raises(ModelRetry, match="Unknown skill"):
        await tools.activate_agent_impl(deps, "nope")


@respx.mock
async def test_activate_agent_impl_surfaces_transport_error(deps: TurnDeps) -> None:
    respx.post(ACTIVATE_AGENT_BACKCHANNEL).mock(side_effect=httpx.ConnectError("boom"))

    result = await tools.activate_agent_impl(deps, "study")

    assert "error" in result
