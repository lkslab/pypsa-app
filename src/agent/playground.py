"""The playground agent: Bob in a teaching mode, over the toy models.

A session runs this agent while its active skill is `playground`
(`agent.bob.agent_for`): a chat opened from the PyPSA playground tile, one
Bob moved there because the first message was a concept question, or one
the user switched with `/playground`. Same identity and knowledge rules as
Bob, a different method (`agent.playground_text.PLAYGROUND`): one concept at
a time, each grounded in one toy model's chart, numbers and code, the
charts that carry a point filed in Findings; and the toy guide for reruns
with changed knobs. Its toolsets are the toy tools (`agent.toymodel_tools`),
the figure bundle tools for a chart of its own, the Findings tools
(`agent.findings_tools`) and the project floor's
`list_networks`/`activate_skill`, the latter being how the user leaves for
the study or the main mode once they confirm. The toy index is rendered
into the instructions per turn so the agent picks a model without a call;
the Context tab (`services/agent/knowledge_docs.py`) renders the same
blocks.
"""

from pydantic_ai import Agent, RunContext
from pydantic_ai.tools import ToolDefinition

from agent.bob_text import BOB
from agent.deps import TurnDeps
from agent.figure_tools import figure_toolset
from agent.findings_tools import findings_toolset
from agent.interview import KNOWLEDGE_RULES
from agent.playground_text import PLAYGROUND, TOY_GUIDE
from agent.project_tools import project_toolset
from agent.skills import skill_descriptions
from agent.study_types import study_type_instructions
from agent.tools import (
    monitor_instructions,
    project_instructions,
    session_instructions,
    tools_available,
)
from agent.toymodel_tools import toy_index_text, toy_toolset

INSTRUCTIONS = (
    f"{BOB}\n{KNOWLEDGE_RULES}\n{PLAYGROUND}\n{TOY_GUIDE}"
    "\nSkills the user can activate:\n" + skill_descriptions()
)

_FLOOR = frozenset({"list_networks", "activate_skill"})
_OWN_FIGURES = frozenset({"create_figure", "regenerate_figure"})


async def _floor_only(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:  # noqa: ARG001 the filter's shape
    """Of the project floor, the playground keeps the two back-channel tools."""
    return tool_def.name in _FLOOR


async def _own_figures(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:  # noqa: ARG001 the filter's shape
    """Of the figure tools, the scripted chart-of-your-own paths, no static images."""
    return tool_def.name in _OWN_FIGURES


playground_agent: Agent[TurnDeps, str] = Agent(
    deps_type=TurnDeps,
    instructions=INSTRUCTIONS,
    toolsets=[
        ts.filtered(tools_available)
        for ts in (
            toy_toolset,
            figure_toolset.filtered(_own_figures),
            findings_toolset,
            project_toolset.filtered(_floor_only),
        )
    ],
)
playground_agent.instructions(project_instructions)
playground_agent.instructions(monitor_instructions)


@playground_agent.instructions
def toy_index_instructions(ctx: RunContext[TurnDeps]) -> str:
    """The toy index: the directory scripts import from, one line per model."""
    return toy_index_text(ctx.deps)


# The tile the chat was opened from, then the session's own text last.
playground_agent.instructions(study_type_instructions)
playground_agent.instructions(session_instructions)
