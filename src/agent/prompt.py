"""The instruction text a turn hands the model, composed from the context tree.

Every block is a pure function of the turn's `TurnDeps` and the run's
messages so far, rendered from `agent.context.TREE` (Bob's `SYSTEM.md` root
plus his `agents/bob.md` body, and the fragments below it), so the live
agent (`agent.tools`) and the Context tab (`services/agent/knowledge_docs.py`)
render the very same words through `instruction_blocks`. There is one agent
and no mode: which block a request carries follows the turn's state and the
skills in effect (`agent.skillset`):

- the agent's prompt, always;
- the project sentence (`project_instructions_text`), with a project;
- the landing block (`landing_text`: networks, specs, a State line), with a
  project;
- once the study skill is in effect, its manner, the core and the block for
  the study's stage (`study_text`), the chat block without a project;
- once the playground skill is, the toy index
  (`agent.toymodel_tools.toy_index_text`);
- the tile the chat was opened from (`agent.study_types.study_type_text`);
- the session's own instructions, then the monitor notice, last.

Instructions are re-read on every model request, so a skill loaded mid-turn
adds its blocks to the very next request.
"""

from collections.abc import Sequence
from pathlib import Path

from pydantic_ai.messages import ModelMessage

from agent.artifact_tools import SPECS_HEADING, render_specs
from agent.context import TREE
from agent.deps import TurnDeps
from agent.project_dir import project_dir_path
from agent.schemas import ProjectDirInfo, ProjectNetwork, Stage, WorkflowStatus
from agent.skillset import PLAYGROUND_SKILL, STUDY_SKILL, active_skills
from agent.study_types import study_type_text
from agent.toymodel_tools import toy_index_text

_STAGE_FRAGMENTS: dict[Stage, str] = {
    "scoping": "stage-scoping",
    "pre-bundle": "stage-pre-bundle",
    "post-oracle": "stage-post-oracle",
}


def _block(fragment: str, **values: str) -> str:
    """A fragment as a block: rendered, one trailing newline."""
    return TREE.render(fragment, **values) + "\n"


def agent_text(active_agent: str | None = None) -> str:
    """The agent's root prose plus its own body."""
    return TREE.prompt(TREE.primary(active_agent))


def project_instructions_text(
    root: Path,
    workflow: str | None,
    status: WorkflowStatus = "absent",
    error: str | None = None,
) -> str:
    """The sentence that tells the model about a session's project checkout.

    `status` is the backend's workflow status at turn start and picks the
    clause that says what to do about the checkout: nothing when ready, wait
    while a clone is in flight, relay the reason when the last one failed,
    request one otherwise.
    """
    if status == "ready":
        checkout = TREE.render("checkout", workflow=workflow or "")
        clause = ""
    elif status == "cloning":
        checkout = TREE.render("checkout-cloning")
        clause = " " + TREE.render("workflow-cloning")
    elif status == "failed":
        checkout = TREE.render("checkout-failed")
        clause = " " + TREE.render("workflow-failed", error=error or "")
    else:
        checkout = TREE.render("no-checkout")
        clause = " " + TREE.render("workflow-absent")
    return TREE.render("project", root=str(root), checkout=checkout, clause=clause)


def _network_line(network: ProjectNetwork) -> str:
    parts = [
        "solved" if network.solved else "not solved",
        f"from run {network.source_run_id}" if network.source_run_id else "brought in",
    ]
    if network.new_since_reply:
        parts.append("new since your last reply")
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
    and a State line saying how they got there."""
    lines = [TREE.render("landing-heading")]
    lines += [_network_line(n) for n in project.networks] or ["- none yet"]
    lines.append(SPECS_HEADING)
    lines.append(
        render_specs(project.specs)
        if project.specs is not None
        else "specs.yaml not readable"
    )
    runs = sorted({n.source_run_id for n in project.networks if n.source_run_id})
    if runs:
        lines.append(TREE.render("state-study", runs=", ".join(runs)))
    elif project.networks:
        lines.append(TREE.render("state-own"))
    else:
        lines.append(TREE.render("state-empty"))
    return "\n".join(lines) + "\n"


def study_text(stage: Stage) -> str:
    """The study's method as a turn at `stage` reads it: its manner, the core
    every stage shares, then the block for this stage only."""
    return "\n".join(
        [_block("study-manner"), _block("study-core"), _block(_STAGE_FRAGMENTS[stage])]
    )


def study_method() -> str:
    """The whole method in stage order, for readers and tests; a turn never
    carries more than the core and its own stage's block."""
    blocks = [
        _block("study-manner"),
        _block("study-core"),
        *(_block(f) for f in _STAGE_FRAGMENTS.values()),
    ]
    return "\n".join(blocks)


def chat_text() -> str:
    """The block of a study session without a project."""
    return _block("chat")


def monitor_notice(deps: TurnDeps) -> str:
    """Tell the model what it is already watching and what settled since its
    last turn, so it never re-arms a monitor already waking this session and
    never misses a watch that cleared without its own delivery turn. Once a
    tool has halted the turn, appends the halt notice that strips every tool
    from the model's next (and last) request this turn.

    Takes `TurnDeps` directly (not a `RunContext`) so a subagent's own
    instructions function (`subagent_tools._monitor_instructions`) can call it
    straight off `ctx.deps.turn` without fabricating a `RunContext`.
    """
    monitors = deps.monitors
    lines: list[str] = []
    if monitors is not None and (monitors.armed or monitors.notes):
        if monitors.armed:
            lines.append(TREE.render("armed-monitors"))
            lines += [
                f"- {m.kind} {m.name}, id {m.subject_id}, monitor {m.id}, "
                f"armed {m.started_at}, deadline {m.deadline or 'none'}"
                for m in monitors.armed
            ]
        if monitors.notes:
            lines.append(TREE.render("since-last-turn"))
            lines += [f"- {note}" for note in monitors.notes]
    if deps.halt is not None:
        lines.append(TREE.render("halt", reason=deps.halt))
    return "\n".join(lines)


def instruction_blocks(
    deps: TurnDeps, messages: Sequence[ModelMessage] = ()
) -> list[str]:
    """Every block this turn's model request carries, in order, empty ones
    dropped. See the module docstring for which block shows when."""
    skills = active_skills(deps, messages)
    project = deps.project
    blocks = [agent_text(deps.active_agent)]
    if project is not None:
        blocks.append(
            project_instructions_text(
                project_dir_path(project),
                project.workflow_url,
                project.workflow_status,
                project.workflow_error,
            )
        )
        blocks.append(landing_text(project))
    if STUDY_SKILL in skills:
        blocks.append(chat_text() if project is None else study_text(project.stage))
    if PLAYGROUND_SKILL in skills:
        blocks.append(toy_index_text(deps))
    blocks.append(study_type_text(deps.study_type))
    blocks.append(deps.instructions or "")
    blocks.append(monitor_notice(deps))
    return [block for block in blocks if block.strip()]


def compose(deps: TurnDeps, messages: Sequence[ModelMessage] = ()) -> str:
    """The blocks joined by one blank line, the text a request carries."""
    return "\n\n".join(
        block.strip("\n") for block in instruction_blocks(deps, messages)
    )
