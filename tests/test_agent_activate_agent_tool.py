"""activate_agent: the back-channel tool the model calls to switch the
session between agents, after the user confirms for the study and on its own
reading for the playground. No prepare gate, since the whole point is moving
Bob's session into one. Opening the playground also flips the turn's own
`active_agent`, so the very next request of Bob's turn composes the
playground's instructions and tools.
"""

import json

import httpx
import pytest
import respx

from agent import workdir
from agent.deps import TurnDeps
from tests.helpers.agent import tool_names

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

    result = await workdir.activate_agent_impl(deps, "study")

    assert route.called
    assert json.loads(route.calls[0].request.content) == {"agent": "study"}
    assert result == {"active_agent": "study"}


@respx.mock
async def test_activate_agent_impl_surfaces_unknown_agent_error(
    deps: TurnDeps,
) -> None:
    respx.post(ACTIVATE_AGENT_BACKCHANNEL).mock(
        return_value=httpx.Response(422, json={"detail": "Unknown agent: 'nope'"})
    )

    result = await workdir.activate_agent_impl(deps, "nope")

    assert result == {"error": "Unknown agent: 'nope'"}


@respx.mock
async def test_activate_agent_impl_surfaces_transport_error(deps: TurnDeps) -> None:
    respx.post(ACTIVATE_AGENT_BACKCHANNEL).mock(side_effect=httpx.ConnectError("boom"))

    result = await workdir.activate_agent_impl(deps, "study")

    assert "error" in result


@respx.mock
async def test_activate_playground_flips_the_turn_to_the_playground(
    deps: TurnDeps,
) -> None:
    from pathlib import Path

    from agent.project_tools import project_toolset
    from agent.prompt import compose
    from agent.schemas import KnowledgeConfig
    from tests.helpers.agent import run_context

    deps.knowledge = KnowledgeConfig(
        root=str(Path(__file__).parent / "fixtures" / "knowledge")
    )
    respx.post(ACTIVATE_AGENT_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json={"active_agent": "playground"})
    )
    tool = project_toolset.tools["activate_agent"]

    result = await tool.function(run_context(deps), "playground")

    assert deps.active_agent == "playground"
    assert result == {"active_agent": "playground"}
    # The next request of this turn is the playground's, toy index included.
    instructions = compose(deps)
    assert "This session is the PyPSA playground" in instructions
    assert "merit-order-dispatch" in instructions


@respx.mock
async def test_activate_study_leaves_the_turn_flag_alone(deps: TurnDeps) -> None:
    from agent.project_tools import project_toolset
    from tests.helpers.agent import run_context

    respx.post(ACTIVATE_AGENT_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json={"active_agent": "study"})
    )
    tool = project_toolset.tools["activate_agent"]

    result = await tool.function(run_context(deps), "study")

    assert deps.active_agent is None
    assert result == {"active_agent": "study"}


@respx.mock
async def test_closing_the_playground_sends_its_summary(deps: TurnDeps) -> None:
    route = respx.post(ACTIVATE_AGENT_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json={"active_agent": "study"})
    )

    await workdir.activate_agent_impl(
        deps,
        "study",
        concepts=["merit-order"],
        toy_models=["merit-order-dispatch"],
        suggested_topic="marginal-price-prediction",
    )

    assert json.loads(route.calls[0].request.content) == {
        "agent": "study",
        "concepts": ["merit-order"],
        "toy_models": ["merit-order-dispatch"],
        "suggested_topic": "marginal-price-prediction",
    }


@respx.mock
async def test_leaving_for_bob_posts_his_name(deps: TurnDeps) -> None:
    route = respx.post(ACTIVATE_AGENT_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json={"active_agent": "bob"})
    )

    result = await workdir.activate_agent_impl(deps, "bob")

    assert json.loads(route.calls[0].request.content) == {"agent": "bob"}
    assert result == {"active_agent": "bob"}
