"""Visibility matrix for the three study toolsets: artifact, check, bundle.

They gate on a project with `active_skill == "study"` (the bundle tool also on
the stage being past scoping). This file is the one place asserting the full
light-vs-study matrix instead of scattering it across the per-tool test files.
"""

import httpx
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from agent.bob import BOB, agent_for, bob_agent
from agent.deps import TurnDeps
from agent.schemas import ProjectDirInfo
from agent.tools import agent as consultant
from tests.helpers.agent import tool_names

PROJECT_ID = "11111111-1111-1111-1111-111111111111"

STUDY_TOOLS = {
    "read_artifact",
    "write_artifact",
    "edit_artifact",
    "check_specs",
    "submit_bundle",
}

# save_report is the chat session's report writer and hides once a project is set.
ALWAYS_ON_TOOLS = {"list_networks", "create_workspace", "list_workflow_configs"}


@pytest.fixture
def project() -> ProjectDirInfo:
    return ProjectDirInfo(
        project_id=PROJECT_ID,
        workflow_url="http://repo",
        workdir=f"/nonexistent/projects/{PROJECT_ID}",
        stage="pre-bundle",
    )


@pytest.fixture
async def http():
    async with httpx.AsyncClient() as client:
        yield client


def test_the_turn_agent_follows_the_active_skill() -> None:
    """The consultant runs the study; every other turn is Bob's."""
    assert agent_for("study") is consultant
    assert agent_for(None) is bob_agent
    assert agent_for("other") is bob_agent


async def test_bob_exposes_only_activate_skill(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    """Bob's stub carries one tool, the way back into the study, and his
    own instructions; the consultant's tools stay behind the study skill."""
    deps = TurnDeps(
        app_base_url="http://app:8000", turn_token="tok", http=http, project=project
    )
    seen: dict[str, object] = {}

    def capture(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen["tools"] = {t.name for t in info.function_tools}
        seen["instructions"] = messages[-1].instructions
        return ModelResponse(parts=[TextPart("ok")])

    await bob_agent.run("hi", deps=deps, model=FunctionModel(capture))

    assert seen["tools"] == {"activate_skill"}
    assert BOB.strip("\n") in str(seen["instructions"])


async def test_study_tools_hidden_in_light_mode(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    """The consultant's own gates: no active_skill, even with a project, and
    none of the study tools show up."""
    deps = TurnDeps(
        app_base_url="http://app:8000", turn_token="tok", http=http, project=project
    )

    names = await tool_names(deps)

    assert names & STUDY_TOOLS == set()
    assert ALWAYS_ON_TOOLS <= names


async def test_study_tools_present_when_study_active(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    """active_skill='study' exposes every study tool alongside the always-on ones."""
    deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        project=project,
        active_skill="study",
    )

    names = await tool_names(deps)

    assert STUDY_TOOLS <= names
    assert ALWAYS_ON_TOOLS <= names
