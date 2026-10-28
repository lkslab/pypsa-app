"""The instruction text a turn hands the model, composed from the context tree.

Every block is a pure function of the turn's `TurnDeps`, rendered from
`agent.context.TREE` (Bob's `SYSTEM.md` root plus his `agents/bob.md` body,
and the fragments below it), so the live agent (`agent.tools`) and the
Context tab (`services/agent/knowledge_docs.py`)
render the very same words through `instruction_blocks`. There is one agent
and no mode: which block a request carries follows the turn's state and the
skills in effect (`TurnDeps.skills`):

- the agent's prompt, then the skill catalog, always;
- the project sentence (`project_instructions_text`), with a project, and
  the user's backends when there is a choice;
- the landing block (`landing_text`: networks, specs, a State line), with a
  project;
- the body of every skill in effect, in tree order;
- once the study skill is in effect, its manner, the core and the block for
  the study's stage (`study_text`), the chat block without a project;
- once the playground skill is, the toy index
  (`agent.toymodel_tools.toy_index_text`);
- the session's own instructions, then the monitor notice, last.

Instructions are re-read on every model request, so a skill loaded mid-turn
adds its blocks to the very next request.
"""

from collections.abc import Sequence
from pathlib import Path

from pypsa_app.backend.agent.artifact_tools import SPECS_HEADING, render_specs
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.project_dir import project_dir_path
from pypsa_app.backend.agent.toymodel_tools import toy_index_text
from pypsa_app.backend.schemas.agent import PLAYGROUND_SKILL, STUDY_SKILL
from pypsa_app.backend.schemas.turn import (
    BackendInfo,
    ProjectDirInfo,
    ProjectNetwork,
    RunComparisons,
    Stage,
    StudyInputs,
    WorkflowStatus,
)
from pypsa_app.backend.services.agent.versions import listed
from pypsa_app.backend.services.charts.catalogue import (
    PLOTS,
    input_decision_options,
)
from pypsa_app.backend.services.charts.comparisons import COMPARE_PLOTS
from pypsa_app.backend.services.charts.inputs.catalogue import INPUT_PLOTS, InputPlot

_STAGE_FRAGMENTS: dict[Stage, str] = {
    "scoping": "stage-scoping",
    "pre-bundle": "stage-pre-bundle",
    "post-oracle": "stage-post-oracle",
}


def _block(fragment: str, **values: str) -> str:
    """A fragment as a block: rendered, one trailing newline."""
    return TREE.render(fragment, **values) + "\n"


def agent_text() -> str:
    """The agent's root prose plus its own body."""
    return TREE.prompt(TREE.default)


def skill_catalog_text() -> str:
    """Every skill the model may load, listed on every request, loaded or not."""
    lines = [TREE.render("skill-catalog")]
    lines += [f"- {skill.name}: {skill.description}" for skill in TREE.skills]
    return "\n".join(lines)


def skill_bodies(skills: set[str]) -> list[str]:
    """The body of every skill in effect, in tree order."""
    return [skill.body for skill in TREE.skills if skill.name in skills]


def backends_text(backends: list[BackendInfo]) -> str:
    """The user's backends as a list, the default one marked."""
    default = next((b for b in backends if b.default), None)
    fallback = (
        TREE.render("backends-default", name=default.name)
        if default is not None
        else TREE.render("backends-no-default")
    )
    lines = "\n".join(
        f"- {b.name} ({b.type}{', default' if b.default else ''})" for b in backends
    )
    return TREE.render("backends", fallback=fallback, list=lines)


def project_instructions_text(
    root: Path,
    workflow: str | None,
    status: WorkflowStatus = "absent",
    error: str | None = None,
    model: str | None = None,
    *,
    profiled: bool = True,
) -> str:
    """The sentence that tells the model about a session's project checkout.

    `status` is the backend's workflow status at turn start and picks the
    clause that says what to do about the checkout: nothing when ready, wait
    while a clone is in flight, relay the reason when the last one failed,
    request one otherwise. An unprofiled checkout (`model` known, `profiled`
    False) appends the block that says the knowledge base does not cover it.
    """
    if status == "ready":
        checkout = TREE.render(
            "checkout", workflow=workflow or "", model=model or workflow or ""
        )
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
    text = TREE.render("project", root=str(root), checkout=checkout, clause=clause)
    if model is not None and not profiled:
        text = f"{text}\n\n{TREE.render('unprofiled', model=model)}"
    return text


def _network_line(network: ProjectNetwork) -> str:
    parts = [
        "solved" if network.solved else "not solved",
        f"from run {network.run_id}" if network.run_id else "brought in",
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
    return f"- {name} ({network.path}): " + "; ".join(parts)


PLOTS_HEADING = (
    "Plots each network can draw, by catalogue number (the row id for "
    "`show_plots` is `<path>#<slug>`); a number missing from a network's line "
    "cannot be drawn for it:"
)
LEGEND_HEADING = "The catalogue, number, slug and what the plot answers:"
INPUTS_HEADING = (
    "Input plots of the study's {name} (row id `{head}#<slug>`), framed on "
    "{countries}; they show on its Inputs section:"
)


def _number(slug: str) -> str:
    return slug.split("-", 1)[0]


def _plots_line(network: ProjectNetwork) -> str:
    name = network.name or "unnamed"
    numbers = " ".join(_number(s) for s in network.plots) or "none"
    line = f"- {name} ({network.path}): {numbers}"
    if network.board:
        line += "; on the board: " + " ".join(_number(s) for s in network.board)
    return line


def plot_roles_text() -> str:
    """The catalogue legend, one line per plot, generated off `PLOTS` so it
    never drifts from the code."""
    return "\n".join(f"{p.number:02d} {p.slug}: {p.role}" for p in PLOTS)


def plots_text(networks: Sequence[ProjectNetwork]) -> list[str]:
    """The plots block of the landing text, empty without a drawable plot."""
    if not any(n.plots for n in networks):
        return []
    return [
        PLOTS_HEADING,
        *(_plots_line(n) for n in networks),
        LEGEND_HEADING,
        plot_roles_text(),
    ]


def input_roles_text() -> str:
    """The input catalogue legend, one line per plot, off `INPUT_PLOTS`; a
    plot that leaves a field open names the values it takes."""
    return "\n".join(f"{p.slug}: {p.role}{_open_fields(p)}" for p in INPUT_PLOTS)


def _open_fields(plot: InputPlot) -> str:
    return "".join(
        f" Query `{name}`: {', '.join(options)}."
        for name, options in input_decision_options(plot).items()
    )


def inputs_text(inputs: StudyInputs | None) -> list[str]:
    """The input plots block of the landing text, empty outside a study."""
    if inputs is None:
        return []
    countries = (
        ", ".join(inputs.countries) if inputs.countries else "the default countries"
    )
    lines = [
        INPUTS_HEADING.format(
            name=inputs.name.lower(), head=inputs.row_head, countries=countries
        ),
        "- drawable: " + (" ".join(inputs.plots) or "none"),
    ]
    if inputs.board:
        lines.append("- on the board: " + " ".join(inputs.board))
    if inputs.waiting:
        lines.append("- not drawable yet: " + "; ".join(inputs.waiting))
    lines.append(input_roles_text())
    return lines


COMPARE_HEADING = (
    "Comparisons set a run's scenarios side by side, one statistic each (row "
    "id `<head>#<slug>`, the full slug from the list below); `query` changes "
    "what is compared (metric: any statistic or emissions; by: sector, "
    "carrier, bus_carrier, cost_type; panels; bus_carrier, carrier, sector "
    "filters; relative: share, change, percent_change; reference), and "
    "`networks` swaps in other networks of the project (2 to 12, in order); "
    "they show on the run's Compare section:"
)


def compare_roles_text() -> str:
    """The comparison legend, one line per plot, off `COMPARE_PLOTS`."""
    return "\n".join(f"{p.slug} ({p.form}): {p.role}" for p in COMPARE_PLOTS)


def comparisons_text(comparisons: Sequence[RunComparisons]) -> list[str]:
    """The comparisons block of the landing text, empty without a run that
    has two scenarios to compare."""
    if not comparisons:
        return []
    lines = [COMPARE_HEADING]
    for c in comparisons:
        numbers = " ".join(_number(s) for s in c.plots) or "none"
        line = f"- {c.name} (head {c.row_head}): " + "; ".join(c.networks)
        line += f"; drawable: {numbers}"
        if c.board:
            line += "; on the board: " + " ".join(_number(s) for s in c.board)
        lines.append(line)
    lines.append(compare_roles_text())
    return lines


def landing_text(project: ProjectDirInfo) -> str:
    """The project as Bob finds it: its networks, the plots they can draw,
    the specs' settled keys and a State line saying how they got there."""
    lines = [TREE.render("landing-heading")]
    lines += [_network_line(n) for n in project.networks] or ["- none yet"]
    lines += plots_text(project.networks)
    lines += inputs_text(project.inputs)
    lines += comparisons_text(project.comparisons)
    lines.append(SPECS_HEADING)
    lines.append(
        render_specs(project.specs)
        if project.specs is not None
        else "specs.yaml not readable"
    )
    runs = sorted({n.run_id for n in project.networks if n.run_id})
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
    if deps.asked:
        lines.append(TREE.render("halt-question", keys=listed(deps.asked)))
    elif deps.halt is not None:
        lines.append(TREE.render("halt", reason=deps.halt))
    return "\n".join(lines)


def instruction_blocks(deps: TurnDeps) -> list[str]:
    """Every block this turn's model request carries, in order, empty ones
    dropped. See the module docstring for which block shows when."""
    skills = deps.skills
    project = deps.project
    blocks = [agent_text(), skill_catalog_text()]
    if project is not None:
        blocks.append(
            project_instructions_text(
                project_dir_path(project),
                project.workflow_url,
                project.workflow_status,
                project.workflow_error,
                project.workflow_model,
                profiled=project.profiled,
            )
        )
        if len(deps.backends) > 1:
            blocks.append(backends_text(deps.backends))
        blocks.append(landing_text(project))
    blocks += skill_bodies(skills)
    if STUDY_SKILL in skills:
        blocks.append(chat_text() if project is None else study_text(project.stage))
    if PLAYGROUND_SKILL in skills:
        blocks.append(toy_index_text(deps))
    blocks.append(deps.instructions or "")
    blocks.append(monitor_notice(deps))
    if deps.figures_possible:
        blocks.append(TREE.render("figure-notice"))
    return [block for block in blocks if block.strip()]


def compose(deps: TurnDeps) -> str:
    """The blocks joined by one blank line, the text a request carries."""
    return "\n\n".join(block.strip("\n") for block in instruction_blocks(deps))
