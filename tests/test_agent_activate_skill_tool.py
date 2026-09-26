"""activate_skill: the back-channel tool the model calls to move the session
between skills, after the user confirms for the study and on its own reading
for the playground. No prepare gate, since the whole point is moving a
light-mode session into one. Opening the playground also flips the turn's
own flag so Bob answers from the toy tools in the same turn.
"""

import json

import httpx
import pytest
import respx

from agent import workdir
from agent.deps import TurnDeps
from tests.helpers.agent import tool_names

ACTIVATE_SKILL_BACKCHANNEL = "http://app:8000/api/v1/agent/skill"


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


@respx.mock
async def test_activate_playground_flips_the_turn_and_returns_the_method(
    deps: TurnDeps,
) -> None:
    from pathlib import Path

    from agent.playground_text import PLAYGROUND
    from agent.project_tools import project_toolset
    from agent.schemas import KnowledgeConfig
    from tests.helpers.agent import run_context

    deps.knowledge = KnowledgeConfig(
        root=str(Path(__file__).parent / "fixtures" / "knowledge")
    )
    respx.post(ACTIVATE_SKILL_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json={"active_skill": "playground"})
    )
    tool = project_toolset.tools["activate_skill"]

    result = await tool.function(run_context(deps), "playground")

    assert deps.active_skill == "playground"
    assert result["method"] == PLAYGROUND
    assert "merit-order-dispatch" in result["toy_index"]


@respx.mock
async def test_activate_study_leaves_the_turn_flag_alone(deps: TurnDeps) -> None:
    from agent.project_tools import project_toolset
    from tests.helpers.agent import run_context

    respx.post(ACTIVATE_SKILL_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json={"active_skill": "study"})
    )
    tool = project_toolset.tools["activate_skill"]

    result = await tool.function(run_context(deps), "study")

    assert deps.active_skill is None
    assert "method" not in result


@respx.mock
async def test_closing_the_playground_sends_its_summary(deps: TurnDeps) -> None:
    route = respx.post(ACTIVATE_SKILL_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json={"active_skill": "study"})
    )

    await workdir.activate_skill_impl(
        deps,
        "study",
        concepts=["merit-order"],
        toy_models=["merit-order-dispatch"],
        suggested_topic="marginal-price-prediction",
    )

    assert json.loads(route.calls[0].request.content) == {
        "skill": "study",
        "concepts": ["merit-order"],
        "toy_models": ["merit-order-dispatch"],
        "suggested_topic": "marginal-price-prediction",
    }


@respx.mock
async def test_leaving_for_the_main_mode_posts_a_null_skill(deps: TurnDeps) -> None:
    route = respx.post(ACTIVATE_SKILL_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json={"active_skill": None})
    )

    result = await workdir.activate_skill_impl(deps, None)

    assert json.loads(route.calls[0].request.content) == {"skill": None}
    assert result == {"active_skill": None}
