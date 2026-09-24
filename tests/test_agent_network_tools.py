"""Bob's plotting dispatch: visibility and what it hands back."""

import httpx
import pytest
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RunUsage

from agent.bob import bob_agent
from agent.deps import TurnDeps
from agent.network_analyst import network_agent
from agent.network_tools import plot_network
from agent.schemas import ProjectDirInfo
from tests.helpers.agent import tool_names

PROJECT_ID = "11111111-1111-1111-1111-111111111111"


@pytest.fixture
async def deps():
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            project=ProjectDirInfo(
                project_id=PROJECT_ID, workdir=f"/nonexistent/projects/{PROJECT_ID}"
            ),
        )


class _Ctx:
    def __init__(self, deps: TurnDeps) -> None:
        self.deps = deps
        self.usage = RunUsage()
        self.tool_call_id = "outer-1"


async def test_plot_network_shows_with_a_project_without_exec(deps: TurnDeps) -> None:
    assert "plot_network" in await tool_names(deps, agent=bob_agent)


async def test_plot_network_hidden_without_a_project(deps: TurnDeps) -> None:
    deps.project = None

    assert "plot_network" not in await tool_names(deps, agent=bob_agent)


async def test_plot_network_without_a_model_is_an_error(deps: TurnDeps) -> None:
    result = await plot_network(_Ctx(deps), ["n1"])  # type: ignore[arg-type]

    assert result == {"error": "No model is configured for this turn."}


async def test_plot_network_returns_the_brief_as_a_dict(deps: TurnDeps) -> None:
    def analyst(messages, info: AgentInfo) -> ModelResponse:
        tool = next(
            t.name for t in info.output_tools if t.name.endswith("NetworkBrief")
        )
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name=tool,
                    args={
                        "network_ids": ["n1"],
                        "names": ["mine"],
                        "solved": False,
                        "plain_summary": "A small network.",
                    },
                )
            ]
        )

    deps.model = FunctionModel(analyst)
    with network_agent.override(model=FunctionModel(analyst)):
        result = await plot_network(_Ctx(deps), ["n1"], request="the cost split")  # type: ignore[arg-type]

    assert result["network_ids"] == ["n1"]
    assert result["plain_summary"] == "A small network."
    assert result["figures"] == []
