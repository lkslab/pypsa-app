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

    The toolsets are the assistant agent's, gated by the deps' active agent
    (`agent.tools._visible`) the way a request is. The model in the context
    is a stand-in: no request is made, the hooks only look at the deps.
    """
    ctx: RunContext[TurnDeps] = RunContext(
        deps=deps, model=TestModel(), usage=RunUsage()
    )
    tools = await CombinedToolset(agent.toolsets).get_tools(ctx)
    return [
        ToolSpec(
            name=tool.tool_def.name,
            description=tool.tool_def.description or "",
            parameters=dict(tool.tool_def.parameters_json_schema),
        )
        for tool in tools.values()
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
