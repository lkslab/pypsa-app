"""The assistant's instruction composers; `primary.INSTRUCTIONS` fixes their order."""

from pathlib import Path

from pydantic_ai import RunContext

from pypsa_app.backend.agent import study_tools
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.schemas.turn import BackendInfo
from pypsa_app.backend.services.models import model_listing
from pypsa_app.backend.settings import settings


def primary_instructions(ctx: RunContext[TurnDeps]) -> str:
    """The primary text."""
    del ctx
    return TREE.primary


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


def _choosing_rule(bound: str | None) -> str:
    """How the assistant picks the model for an uncloned project, by registry size."""
    shared = TREE.render("choose-model-shared")
    models = model_listing().models
    if len(models) <= 1:
        return TREE.render("choose-model-one", shared=shared)
    default = settings.default_model
    lines = "\n".join(
        f"- {m.id} ({m.display_name}{', default' if m.id == default else ''})"
        for m in models
    )
    binding = bound or (
        f"no model yet, a clone without arguments takes the default `{default}`"
    )
    return TREE.render(
        "choose-model-several", models=lines, bound=binding, shared=shared
    )


def project_instructions(ctx: RunContext[TurnDeps]) -> str:
    """Tell the model about the session's project working tree."""
    deps = ctx.deps
    root = Path(deps.project.workdir)
    workflow = deps.project.workflow_url
    model_id = deps.project.model_id
    checkout = (
        TREE.render("checkout", workflow=workflow, model=model_id or workflow)
        if workflow
        else TREE.render("no-checkout")
    )
    project_context = TREE.render("project", root=str(root), checkout=checkout)
    if not workflow:
        return f"{project_context} {_choosing_rule(model_id)}"
    text = project_context
    if model_id is None:
        text = f"{text}\n\n{TREE.render('unprofiled')}"
    return text


def study_instructions(ctx: RunContext[TurnDeps]) -> str | None:
    """The study stage line, then the specs, while the study tools are on."""
    deps = ctx.deps
    if not study_tools.available(deps) or deps.project.stage is None:
        return None
    text = TREE.render("study-stage", stage=deps.project.stage)
    if deps.project.specs_block is not None:
        specs = TREE.render("study-specs", specs=deps.project.specs_block)
        text = f"{text}\n\n{specs}"
    return text


def backends_instructions(ctx: RunContext[TurnDeps]) -> str | None:
    """The backends notice, when the user has more than one backend."""
    if len(ctx.deps.backends) <= 1:
        return None
    return _backends_notice(ctx.deps.backends)


def model_context_instructions(ctx: RunContext[TurnDeps]) -> str | None:
    """The bound model's context fragments, in file-name order."""
    knowledge = ctx.deps.knowledge
    if knowledge is None:
        return None
    fragments = [text.strip() for text in knowledge.context()]
    return "\n\n".join(fragments) if fragments else None


def skill_instructions(ctx: RunContext[TurnDeps]) -> str:
    """The body of every loaded skill, in tree order."""
    return "\n\n".join(
        skill.body.rstrip("\n")
        for skill in TREE.skills
        if skill.name in ctx.deps.skills
    )


def monitor_instructions(ctx: RunContext[TurnDeps]) -> str | None:
    """Tell the model what it is watching and what settled since its last turn."""
    monitors = ctx.deps.monitors
    if monitors is None:
        return None
    lines: list[str] = []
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
    return "\n".join(lines) or None


def halt_instructions(ctx: RunContext[TurnDeps]) -> str | None:
    """The halt notice, once a tool has halted the turn."""
    if ctx.deps.halt is None:
        return None
    return TREE.render("halt", reason=ctx.deps.halt)


def view_instructions(ctx: RunContext[TurnDeps]) -> str | None:
    """What the user has on screen, when the message carried any."""
    if ctx.deps.view_line is None:
        return None
    return TREE.render("view", line=ctx.deps.view_line)
