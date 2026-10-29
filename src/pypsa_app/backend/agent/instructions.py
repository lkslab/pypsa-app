"""The assistant's instruction composers, in the order `INSTRUCTIONS` joins them."""

from collections.abc import Callable
from pathlib import Path

from pydantic_ai import RunContext

from pypsa_app.backend.agent import study_tools
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.schemas.turn import BackendInfo


def agent_instructions(ctx: RunContext[TurnDeps]) -> str:
    """The primary's root prose and body, then the skill catalog.

    Every skill is listed on every request, so the prefix stays stable.
    """
    invoked = ctx.deps.invoked_skills
    lines = [TREE.render("skill-catalog")]
    lines += [
        f"- {skill.name}{' [invoked by the user]' if skill.name in invoked else ''}: "
        f"{skill.description}"
        for skill in TREE.skills
    ]
    return f"{TREE.prompt(TREE.default)}\n" + "\n".join(lines)


def _backends_notice(backends: list[BackendInfo]) -> str:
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


def project_instructions(ctx: RunContext[TurnDeps]) -> str:
    """Tell the model about the session's project working tree.

    Workflow lines need an exec config, the backends list needs a choice.
    """
    deps = ctx.deps
    root = Path(deps.project.workdir)
    workflow = deps.project.workflow_url
    model = deps.project.workflow_model
    checkout = (
        TREE.render("checkout", workflow=workflow, model=model or workflow)
        if workflow
        else TREE.render("no-checkout")
    )
    project_context = TREE.render("project", root=str(root), checkout=checkout)
    empty_clause = TREE.render("empty-directory")
    text = f"{project_context} {empty_clause}"
    if model is not None and not deps.project.profiled:
        text = f"{text}\n\n{TREE.render('unprofiled', model=model)}"
    if study_tools.available(deps) and deps.project.stage is not None:
        text = f"{text}\n\n{TREE.render('study-stage', stage=deps.project.stage)}"
        if deps.project.specs_block is not None:
            specs = TREE.render("study-specs", specs=deps.project.specs_block)
            text = f"{text}\n\n{specs}"
    if len(deps.backends) > 1:
        text = f"{text}\n\n{_backends_notice(deps.backends)}"
    chart_guide = TREE.render("chart-guide")
    if deps.exec is None:
        return f"{text}\n\n{TREE.render('exec-disabled')}\n\n{chart_guide}"
    analysis_notice = TREE.render("analysis-exec")
    workflow_notice = TREE.render("exec-workflow")
    return f"{text}\n\n{analysis_notice}\n\n{workflow_notice}\n\n{chart_guide}"


def skill_instructions(ctx: RunContext[TurnDeps]) -> str:
    """The body of every loaded skill, in tree order."""
    return "\n\n".join(
        skill.body.rstrip("\n")
        for skill in TREE.skills
        if skill.name in ctx.deps.skills
    )


def session_instructions(ctx: RunContext[TurnDeps]) -> str:
    """Extra instructions the user set for this session."""
    return ctx.deps.instructions or ""


def monitor_notice(deps: TurnDeps) -> str:
    """Tell the model what it is watching and what settled since its last turn.

    Once a tool has halted the turn, appends the halt notice. Takes `TurnDeps`
    directly so a caller holding only the deps needs no `RunContext`.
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


def monitor_instructions(ctx: RunContext[TurnDeps]) -> str:
    """The instructions wiring for `monitor_notice`, see it for the wording."""
    return monitor_notice(ctx.deps)


INSTRUCTIONS: list[Callable[[RunContext[TurnDeps]], str]] = [
    agent_instructions,
    project_instructions,
    skill_instructions,
    session_instructions,
    monitor_instructions,
]
