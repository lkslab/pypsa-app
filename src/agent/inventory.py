"""The tool definitions a turn hands the model, listed for an observer.

Every turn sends the model the name, description and parameter schema of each
tool its toolsets expose for the turn's deps: the exec tools only with a
project, the knowledge and policy tools only with a knowledge config, and so
on, decided by each toolset's `prepare` hook. `visible_tools` runs those hooks
against a deps object the way a run would, so the Context tab can show the
very definitions a session's model reads at turn start; `subagent_tools`
does the same for a nested agent's toolset.
"""

from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel
from pydantic_ai import RunContext
from pydantic_ai.models.test import TestModel
from pydantic_ai.toolsets import AbstractToolset, CombinedToolset
from pydantic_ai.usage import RunUsage

from agent.deps import TurnDeps
from agent.subagents import SubagentSpec
from agent.tools import agent


class ToolSpec(BaseModel):
    """One tool as the model sees it."""

    name: str
    description: str
    parameters: dict[str, Any]


async def _list_tools(
    toolsets: Sequence[AbstractToolset[Any]], deps: Any
) -> list[ToolSpec]:
    """The tools the toolsets expose for `deps`, in the order the model gets them.

    The model in the context is a stand-in: no request is made, the hooks
    only look at the deps.
    """
    ctx: RunContext[Any] = RunContext(deps=deps, model=TestModel(), usage=RunUsage())
    tools = await CombinedToolset(toolsets).get_tools(ctx)
    return [
        ToolSpec(
            name=tool.tool_def.name,
            description=tool.tool_def.description or "",
            parameters=dict(tool.tool_def.parameters_json_schema),
        )
        for tool in tools.values()
    ]


async def visible_tools(deps: TurnDeps) -> list[ToolSpec]:
    """The tools a turn with `deps` exposes, in the order the model gets them."""
    return await _list_tools(agent.toolsets, deps)


async def subagent_tools(spec: SubagentSpec, deps: TurnDeps) -> list[ToolSpec]:
    """The tools a nested agent exposes, listed against stand-in deps."""
    return await _list_tools(spec.agent.toolsets, spec.stub_deps(deps))
