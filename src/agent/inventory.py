"""The tool definitions a turn hands the model, listed for an observer.

Every turn sends the model the name, description and parameter schema of each
tool its toolsets expose for the turn's deps: the exec tools only with a
project, the knowledge and policy tools only with a knowledge config, and so
on, decided by each toolset's `prepare` hook. `visible_tools` runs those hooks
against a deps object the way a run would, so the Context tab can show the
very definitions a session's model reads at turn start; `subagent_tools`
does the same for a nested agent's toolset.
"""

from typing import Any

from pydantic import BaseModel
from pydantic_ai import RunContext
from pydantic_ai.models.test import TestModel
from pydantic_ai.toolsets import CombinedToolset
from pydantic_ai.usage import RunUsage

from agent.deps import TurnDeps
from agent.nested_agents import SubagentSpec
from agent.tools import agent


class ToolSpec(BaseModel):
    """One tool as the model sees it."""

    name: str
    description: str
    parameters: dict[str, Any]


async def visible_tools(deps: TurnDeps) -> list[ToolSpec]:
    """The tools a turn with `deps` exposes, in the order the model gets them.

    Read off one request of the assistant agent against a stand-in model
    that answers at once, so the list is exactly what a model is handed:
    every toolset gated by the deps (`agent.tools._visible`) and the skills'
    `load_capability` tool. No provider is called.
    """
    model = TestModel(call_tools=[], custom_output_text="ok")
    await agent.run("list the tools", deps=deps, model=model)
    params = model.last_model_request_parameters
    assert params is not None  # noqa: S101 the run above made one request
    return [
        ToolSpec(
            name=tool.name,
            description=tool.description or "",
            parameters=dict(tool.parameters_json_schema),
        )
        for tool in params.function_tools
    ]


async def subagent_tools(spec: SubagentSpec, deps: TurnDeps) -> list[ToolSpec]:
    """The tools a nested agent exposes, listed against stand-in deps."""
    ctx: RunContext[Any] = RunContext(
        deps=spec.stub_deps(deps), model=TestModel(), usage=RunUsage()
    )
    tools = await CombinedToolset(spec.agent.toolsets).get_tools(ctx)
    return [
        ToolSpec(
            name=tool.tool_def.name,
            description=tool.tool_def.description or "",
            parameters=dict(tool.tool_def.parameters_json_schema),
        )
        for tool in tools.values()
    ]
