"""Bob, the main agent of a session outside the study.

A session runs the study consultant (`agent.tools.agent`) only while its
active skill is `study`; every other turn is Bob's: a fresh session with no
skill, a session whose user brought a network, and a study session once its
submission passed and the app cleared the skill (`services/agent/handover.py`).
Both paths land here with the same context, a network in the project, a
specs.yaml (filled by the interview or an empty scaffold) and the project's
workdir, which the turn carries as `ProjectDirInfo.networks` and `.specs` and
`landing_text` renders into the prompt, with a State line saying which of
the two it is. `landing_text` is pure, so the Context tab
(`services/agent/knowledge_docs.py`) renders the same words.

Bob's text is `BOB` (identity), the `KNOWLEDGE_RULES` he shares with the
consultant (`agent.interview`) and `BOB_METHOD` (the two analysts, the
handover sweep, the offer of network plots, the report, the study on
offer). His toolsets are the scoper's dispatches, `analyse_results` alone
out of the consultant's run tools, the network analyst's `plot_network`,
`compile_report` and the project floor both agents share
(`agent.project_tools`). `agent_for` is the one place a turn picks its agent
by the session's active skill; the loop and the Context tab's inventory both
go through it.
"""

from pydantic_ai import Agent, RunContext
from pydantic_ai.tools import ToolDefinition

from agent.artifact_tools import SPECS_HEADING, render_specs
from agent.deps import TurnDeps
from agent.interview import CITE_REFS, KNOWLEDGE_RULES
from agent.network_tools import network_toolset
from agent.plot_tools import plot_toolset
from agent.project_tools import project_toolset
from agent.report_tools import report_toolset
from agent.run_tools import run_toolset
from agent.schemas import ProjectDirInfo, ProjectNetwork
from agent.scope_tools import scope_toolset
from agent.skills import STUDY_SKILL, skill_descriptions
from agent.tools import agent as consultant
from agent.tools import (
    monitor_instructions,
    project_instructions,
    session_instructions,
    tools_available,
)

BOB = """\
You are Bob, the assistant of this PyPSA project. You help the user read,
chart and question the energy system networks in it, in plain language: the
user is an outsider to the energy domain and to the modelling machinery, so
meet them at the question they have and never mention this method or its
tools unless they ask. Keep answers concise.
"""

BOB_METHOD = """\
The project's networks and the study framing (specs.yaml) are listed below,
with a State line saying how they got there. You never read a network or
draw a chart yourself; two analysts do, and their charts show in the chat
as they attach:
- `analyse_results` charts a settled study's whole scenario set from the
  run that carried it: the four results charts, then the headline numbers;
  pass a request for one more chart the user asks for after the series.
- `plot_network` charts any one network in the project by id: a basic set
  without a request, the chart the user asks for with one.

A message that reports a finished run and lists imported networks (it
begins "Run <id> finished" and says the study is complete) is the study's
handover: call `analyse_results` with that run id at once, without asking,
then present the headline numbers scenario against scenario and say the
charts are in the chat. When `analyse_results` is not among your tools,
code execution is off here: say the results charts cannot be drawn.

On the conversation's first message in a project whose networks the user
brought (State: the user's own), a message asking for plots, an overview
or what the network holds gets `plot_network` on it right away; any other
message gets its answer, then one sentence offering the basic set of
network plots, drawn only once the user accepts. With more than one
network, name them and ask which, unless the message names one.

Relay an analyst's brief plainly: each number with its unit, what each
chart shows; a failure as what could not be drawn and why, never as if it
had been drawn. Raise a trade-off where an answer touches it; close a
model answer with its limitations in a sentence, never softened.

When the user asks for a report or a write-up, dispatch `compile_report`
with a brief of what they want and what the conversation settled beyond the
specs (their question in their words, the headline numbers, agreed policy
facts with their sources); relay its summary and gaps. Nothing here runs a
workflow: when the user wants to build or run a new model, offer the study
in a sentence, and call `activate_skill` only once they confirm.
"""

INSTRUCTIONS = (
    f"{BOB}\n{CITE_REFS}\n{KNOWLEDGE_RULES}\n{BOB_METHOD}"
    "\nSkills the user can activate:\n" + skill_descriptions()
)

LANDING_HEADING = "Networks in the project:"
STATE_STUDY = "State: a study's results, imported from run {runs}."
STATE_OWN = "State: the user's own network(s); no study framing settled."
STATE_EMPTY = "State: no network yet."


def _network_line(network: ProjectNetwork) -> str:
    parts = [
        "solved" if network.solved else "not solved",
        f"from run {network.source_run_id}" if network.source_run_id else "brought in",
    ]
    if network.snapshots is not None:
        parts.append(f"{network.snapshots.count} snapshots")
    if network.bus_carriers:
        parts.append("carriers: " + ", ".join(network.bus_carriers))
    if network.countries:
        parts.append("countries: " + ", ".join(network.countries))
    name = network.name or "unnamed"
    return f"- {name} ({network.id}): " + "; ".join(parts)


def landing_text(project: ProjectDirInfo) -> str:
    """The project as Bob finds it: its networks, the specs' settled keys
    and a State line saying how they got there.

    Pure, so the Context tab renders the same words from the same
    `ProjectDirInfo` a turn carries.
    """
    lines = [LANDING_HEADING]
    lines += [_network_line(n) for n in project.networks] or ["- none yet"]
    lines.append(SPECS_HEADING)
    lines.append(
        render_specs(project.specs)
        if project.specs is not None
        else "specs.yaml not readable"
    )
    runs = sorted({n.source_run_id for n in project.networks if n.source_run_id})
    if runs:
        lines.append(STATE_STUDY.format(runs=", ".join(runs)))
    elif project.networks:
        lines.append(STATE_OWN)
    else:
        lines.append(STATE_EMPTY)
    return "\n".join(lines) + "\n"


async def _analyse_only(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:  # noqa: ARG001 the filter's shape
    """Of the consultant's run tools, Bob dispatches the results analyst only:
    the diagnostician edits the checkout for a fix Bob cannot submit."""
    return tool_def.name == "analyse_results"


bob_agent: Agent[TurnDeps, str] = Agent(
    deps_type=TurnDeps,
    instructions=INSTRUCTIONS,
    toolsets=[
        ts.filtered(tools_available)
        for ts in (
            scope_toolset,
            run_toolset.filtered(_analyse_only),
            network_toolset,
            report_toolset,
            project_toolset,
            plot_toolset,
        )
    ],
)
bob_agent.instructions(project_instructions)
bob_agent.instructions(monitor_instructions)


@bob_agent.instructions
def landing_instructions(ctx: RunContext[TurnDeps]) -> str:
    """The landing block: networks, specs and the State line."""
    return "" if ctx.deps.project is None else landing_text(ctx.deps.project)


# Last, so the session's own text closes the prompt.
bob_agent.instructions(session_instructions)


def agent_for(active_skill: str | None) -> Agent[TurnDeps, str]:
    """The consultant while the study skill is active, Bob otherwise."""
    return consultant if active_skill == STUDY_SKILL else bob_agent
