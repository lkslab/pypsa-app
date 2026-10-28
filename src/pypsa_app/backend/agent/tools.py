"""The assistant agent and its tools.

Most tools call a pypsa-app service through `agent.calls`, over the turn's own
access. The exec tools also run commands through the executor seam and need
both an exec config and a project.

A model-facing tool must meet the typed-tool criterion in docs/agent.md;
anything else is skill text plus exec.

`TOOLSETS` maps every `TOOLSET_NAMES` entry to its toolset object, and `_visible`
is the one gate every toolset is wrapped in. Instructions are composed from the
packaged context tree (`TREE`), with code filling in only the values it alone
has (paths, workflow urls, monitor state).
"""

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Annotated, Any

from pydantic import Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import AbstractToolset, FunctionToolset

from pypsa_app.backend.agent import (
    calls,
    effects,
)
from pypsa_app.backend.agent import (
    diagnostician as _diagnostician,  # noqa: F401 registers the subagent
)
from pypsa_app.backend.agent.artifact_tools import artifact_toolset
from pypsa_app.backend.agent.bundle_tools import bundle_toolset
from pypsa_app.backend.agent.calls import CallError, CallRefusal
from pypsa_app.backend.agent.chart_tools import chart_toolset
from pypsa_app.backend.agent.check_tools import check_toolset
from pypsa_app.backend.agent.context import TOOLSET_NAMES, TREE
from pypsa_app.backend.agent.deps import TurnDeps, halt_turn
from pypsa_app.backend.agent.exec_tools import (
    cancel_run_impl,
    edit_file_impl,
    get_run_status_impl,
    read_file_impl,
    run_config_impl,
    run_python_impl,
    run_shell_impl,
    snakemake_impl,
    write_file_impl,
)
from pypsa_app.backend.agent.knowledge_tools import knowledge_toolset
from pypsa_app.backend.agent.policy_tools import policy_toolset
from pypsa_app.backend.agent.project_dir import exec_enabled as _exec_enabled
from pypsa_app.backend.agent.project_dir import project_dir_path as _project_dir_path
from pypsa_app.backend.agent.project_dir import project_present as _project_present
from pypsa_app.backend.agent.project_dir import study_loaded as _study_loaded
from pypsa_app.backend.agent.runs_tools import runs_toolset
from pypsa_app.backend.agent.skill_tools import skill_toolset, toolsets_in_effect
from pypsa_app.backend.agent.subagents import (
    DELEGATING_TOOL_NAMES,
    REGISTRY,
    DelegationFailure,
    dump_output,
    run_subagent,
    toolset_tool_names,
    verify_registry,
)
from pypsa_app.backend.errors import ErrorCode
from pypsa_app.backend.schemas.agent import LOAD_TOOL_NAME
from pypsa_app.backend.schemas.turn import ArmedMonitor, BackendInfo, MonitorContext
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.agent.turn_actions import WORKFLOW_CLONE_TASK_NAME
from pypsa_app.backend.tasks.conversions import list_networks as list_project_networks
from pypsa_app.backend.utils.refs import network_ref

logger = logging.getLogger(__name__)

# Per-turn ceiling on tool calls (loop.py wires this into UsageLimits), a
# backstop against a model stuck re-calling tools instead of ending its turn.
TOOL_CALL_BUDGET = 25


core_toolset: FunctionToolset[TurnDeps] = FunctionToolset()

# Toolset name (agents/*.md's own `tools:` list) -> the toolset object.
# Keyed by `TOOLSET_NAMES`, checked below at import time.
TOOLSETS: dict[str, AbstractToolset[TurnDeps]] = {
    "core": core_toolset,
    "knowledge": knowledge_toolset,
    "policy": policy_toolset,
    "chart": chart_toolset,
    "runs": runs_toolset,
    "artifact": artifact_toolset,
    "bundle": bundle_toolset,
    "check": check_toolset,
}

if TOOLSETS.keys() != TOOLSET_NAMES:
    msg = (
        f"TOOLSETS' keys {sorted(TOOLSETS)} do not match "
        f"TOOLSET_NAMES {sorted(TOOLSET_NAMES)}"
    )
    raise RuntimeError(msg)

verify_registry(TREE, REGISTRY, DELEGATING_TOOL_NAMES)


async def delegate(ctx: RunContext[TurnDeps], agent: str, brief: str) -> dict[str, Any]:
    """Run the named subagent on `brief`; its description is built below."""
    spec = REGISTRY.get(agent)
    if spec is None:
        return {"error": f"unknown agent {agent}; known: {', '.join(sorted(REGISTRY))}"}
    result = await run_subagent(spec, brief, ctx)
    if isinstance(result, DelegationFailure):
        return result.model_dump(mode="json")
    output = dump_output(result.output)
    return {**output, "partial": True} if result.partial else output


_DELEGATE_DESCRIPTION = (
    "Hand a self-contained job to a specialist subagent that runs inside this "
    "turn and returns a typed result. `brief` is prose: name everything the "
    "specialist needs (ids, paths, what you want back), because it sees nothing "
    "of this conversation. The result carries `partial: true` when the "
    "specialist's request budget cut it short, or "
    '`{"status": "failed", "reason": ...}` on failure; an unknown agent name '
    'returns `{"error": ...}` listing the known agents. Agents:\n'
    + "\n".join(f"- {spec.name}: {spec.description}" for spec in TREE.subagents())
)
effects.tool(
    core_toolset,
    touches=frozenset(),
    prepare=_exec_enabled,
    description=_DELEGATE_DESCRIPTION,
)(delegate)


def _every_tool_name() -> set[str]:
    names: set[str] = set()
    for toolset in TOOLSETS.values():
        names |= toolset_tool_names(toolset)
    return names


if LOAD_TOOL_NAME in _every_tool_name():
    msg = f"a toolset tool is named {LOAD_TOOL_NAME!r}, the skill loader's name"
    raise RuntimeError(msg)


def _visible(
    name: str,
) -> Callable[[RunContext[TurnDeps], ToolDefinition], Awaitable[bool]]:
    """The gate every `TOOLSETS` entry is wrapped in.

    True while the turn has not halted and `name` is among the toolsets in
    effect: the primary's own plus those of every loaded skill.
    """

    async def visible(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:
        del tool_def
        return ctx.deps.halt is None and name in toolsets_in_effect(ctx.deps)

    return visible


async def _not_halted(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:
    """The halt-only gate the skill loader is wrapped in."""
    del tool_def
    return ctx.deps.halt is None


agent: Agent[TurnDeps, str] = Agent(
    deps_type=TurnDeps,
    instructions=None,
    toolsets=[
        *(ts.filtered(_visible(name)) for name, ts in TOOLSETS.items()),
        skill_toolset.filtered(_not_halted),
    ],
)


@agent.instructions
def agent_instructions(ctx: RunContext[TurnDeps]) -> str:
    """The primary's root prose and body, then the skill catalog.

    Registered first, so the prefix stays stable except for the
    `[invoked by the user]` mark: every skill is listed on every request,
    loaded or not.
    """
    invoked = ctx.deps.invoked_skills
    lines = [TREE.render("skill-catalog")]
    lines += [
        f"- {skill.name}{' [invoked by the user]' if skill.name in invoked else ''}: "
        f"{skill.description}"
        for skill in TREE.skills
    ]
    return f"{TREE.prompt(TREE.default)}\n" + "\n".join(lines)


@effects.tool(core_toolset, touches=frozenset(), prepare=_project_present)
async def list_networks(
    ctx: RunContext[TurnDeps],
) -> list[dict[str, Any]] | dict[str, Any]:
    """List the project's networks: path, name and conversion state.

    A network is identified by its project-relative record `path`; every
    network tool takes that path. Only `ready` entries can be queried, plotted
    or cited (they carry a `ref`). A `converting` entry is still being
    converted, a `failed` one carries its `error`. `run_id` names the run
    that produced it, when known.
    """
    try:
        listing = await calls.acall(
            ctx.deps,
            lambda db, access: list_project_networks(db, access.project),
            action="list_networks",
            write=False,
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    body = listing.model_dump(mode="json")
    result: list[dict[str, Any]] = []
    for entry in body["data"]:
        item = {k: entry[k] for k in ("path", "state", "name") if k in entry}
        for key in ("error", "run_id"):
            if entry.get(key) is not None:
                item[key] = entry[key]
        if entry["state"] == "ready":
            item["ref"] = network_ref(entry["path"])
        result.append(item)
    return result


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


@agent.instructions
def project_instructions(ctx: RunContext[TurnDeps]) -> str:
    """Tell the model about the session's project working tree.

    Directory, clone and chart guidance apply with or without exec. The
    exec-disabled fragment is the only analysis guidance when exec is off, and
    the workflow lines need an exec config. The backends list shows only when
    there is a choice.
    """
    deps = ctx.deps
    if deps.project is None:
        return ""
    root = _project_dir_path(deps.project)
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
    if _study_loaded(deps) and deps.project.stage is not None:
        text = f"{text}\n\n{TREE.render('study-stage', stage=deps.project.stage)}"
    if len(deps.backends) > 1:
        text = f"{text}\n\n{_backends_notice(deps.backends)}"
    chart_guide = TREE.render("chart-guide")
    if deps.exec_config is None:
        return f"{text}\n\n{TREE.render('exec-disabled')}\n\n{chart_guide}"
    analysis_notice = TREE.render("analysis-exec")
    workflow_notice = TREE.render("exec-workflow")
    return f"{text}\n\n{analysis_notice}\n\n{workflow_notice}\n\n{chart_guide}"


@agent.instructions
def skill_instructions(ctx: RunContext[TurnDeps]) -> str:
    """The body of every loaded skill, in tree order."""
    return "\n\n".join(
        skill.body.rstrip("\n")
        for skill in TREE.skills
        if skill.name in ctx.deps.skills
    )


@agent.instructions
def session_instructions(ctx: RunContext[TurnDeps]) -> str:
    """Extra instructions the user set for this session."""
    return ctx.deps.instructions or ""


def monitor_notice(deps: TurnDeps) -> str:
    """Tell the model what it is already watching and what settled since its
    last turn, so it never re-arms a monitor already waking this session and
    never misses a watch that cleared without its own delivery turn. Once a
    tool has halted the turn, appends the halt notice that strips every tool
    from the model's next (and last) request this turn.

    Takes `TurnDeps` directly (not a `RunContext`), so a caller holding only
    the deps needs no fabricated `RunContext`.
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


@agent.instructions
def monitor_instructions(ctx: RunContext[TurnDeps]) -> str:
    """The instructions wiring for `monitor_notice`, see it for the wording."""
    return monitor_notice(ctx.deps)


async def clone_workflow_impl(
    deps: TurnDeps,
    model: str | None = None,
    url: str | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    """Clone the project's workflow in the background."""
    if model is not None and url is not None:
        return {"error": "pass model or url, not both"}
    workflow = model or url
    try:
        cloned = await calls.acall(
            deps,
            lambda db, access: turn_actions.clone_session_workflow(
                db, access, calls.session_of(db, deps), workflow=workflow, ref=ref
            ),
            action="clone_workflow",
        )
    except CallRefusal as e:
        if e.code == ErrorCode.WORKFLOW_READY:
            return {"status": "ready"}
        return await calls.error_result(deps, e)
    except CallError as e:
        return await calls.error_result(deps, e)
    body = cloned.model_dump(mode="json")
    # The turn's monitor snapshot predates this dispatch, so record the
    # armed monitor here for the checkout gate (workflow_not_ready) to
    # halt on within the same turn.
    if deps.monitors is None:
        deps.monitors = MonitorContext()
    deps.monitors.armed.append(
        ArmedMonitor(
            id=str(body["monitor_id"]),
            kind="task",
            subject_id=str(body["task_id"]),
            name=WORKFLOW_CLONE_TASK_NAME,
            started_at=datetime.now(tz=UTC).isoformat(),
        )
    )
    return body


async def monitor_impl(
    deps: TurnDeps,
    subject_id: str,
    timeout: int | None = None,  # noqa: ASYNC109 seconds, wire field, not asyncio
) -> dict[str, Any]:
    """Arm an explicit watch over a run or task."""
    try:
        subject = calls.uuid_arg(subject_id, "subject_id")
        armed = await calls.call(
            deps,
            lambda db, access: turn_actions.arm_session_monitor(
                db,
                access,
                calls.session_of(db, deps),
                subject_id=subject,
                timeout=timeout,
            ),
            action="monitor",
        )
    except CallError as e:
        return await calls.error_result(deps, e)
    body = armed.model_dump(mode="json")
    halt_turn(deps, f"monitor {body['id']} armed on {body['kind']} {body['name']}")
    return body


def _parse_timestamp(value: str | None) -> datetime | None:
    """A model-supplied ISO `updated_at` token, the refusal a bad one earned."""
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError as e:
        raise CallRefusal(
            HTTPStatus.UNPROCESSABLE_ENTITY,
            f"updated_at is not a valid timestamp: {value!r}",
        ) from e


@effects.tool(core_toolset, touches=frozenset())
async def read_report(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Read the session's bound report, its markdown and the `updated_at`
    token save_report needs to save over it, or {"error": "No report yet"}
    before the session's first save.
    """
    deps = ctx.deps
    try:
        report = await calls.call(
            deps,
            lambda db, access: turn_actions.read_report_action(
                db, access, calls.session_of(db, deps)
            ),
            action="read_report",
            write=False,
        )
    except CallRefusal as e:
        if e.status == HTTPStatus.NOT_FOUND:
            return {"error": "No report yet"}
        return await calls.error_result(deps, e)
    except CallError as e:
        return await calls.error_result(deps, e)
    return report.model_dump(mode="json")


@effects.tool(core_toolset, touches=frozenset({"reports", "project-contents"}))
async def save_report(
    ctx: RunContext[TurnDeps],
    markdown: str,
    updated_at: str | None = None,
) -> dict[str, Any]:
    """Save the session's whole report, replacing its markdown.

    Pass the `updated_at` token `read_report` or the previous save returned.
    A stale or missing token, once the report already exists, returns
    {"error": ..., "current": {...}} instead of overwriting it -- merge your
    change into `current["markdown"]` and retry with `current["updated_at"]`.

    Code the reader should be able to rerun goes in a ```{python} cell, since
    a plain ```python fence only displays code. A cell's output comes from the
    reader running the report, so never paste output into the markdown. In a
    cell, open a network as `pypsa.Network("<path>")`, where `<path>` is the
    project-relative record path `list_networks` returns. The code runs in the
    project directory, so that path resolves as written, not as a filesystem
    path of your own.
    """
    deps = ctx.deps
    try:
        expected = _parse_timestamp(updated_at)
        saved = await calls.call(
            deps,
            lambda db, access: turn_actions.save_report_action(
                db,
                access,
                calls.session_of(db, deps),
                expected=expected,
                markdown=markdown,
            ),
            action="save_report",
        )
    except CallRefusal as e:
        if e.code == ErrorCode.REPORT_CONFLICT:
            return {"error": e.detail, "current": e.body["current"]}
        return await calls.error_result(deps, e)
    except CallError as e:
        return await calls.error_result(deps, e)
    return saved.model_dump(mode="json")


@effects.tool(core_toolset, touches=frozenset({"reports", "project-contents"}))
async def edit_report(
    ctx: RunContext[TurnDeps], old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace one snippet of the session's report with another.

    Quote `old_string` exactly from `read_report`'s markdown. It needs no
    `updated_at` token and applies to the report as it is now, so the user's
    saved edits survive. The snippet must be unique: a missing or repeated one
    returns {"error": ...}, so add surrounding context and retry. An empty
    `old_string` starts an empty report (or a session's first one) with
    `new_string`. In a ```{python} cell, open a network as
    `pypsa.Network("<path>")`, where `<path>` is the project-relative record
    path `list_networks` returns. The code runs in the project directory, so
    that path resolves as written, not as a filesystem path of your own.
    """
    deps = ctx.deps
    return await calls.result(
        deps,
        calls.call(
            deps,
            lambda db, access: turn_actions.edit_report_action(
                db, access, calls.session_of(db, deps), old_string, new_string
            ),
            action="edit_report",
        ),
    )


@effects.tool(
    core_toolset, touches=frozenset({"workflow", "session"}), prepare=_project_present
)
async def clone_workflow(
    ctx: RunContext[TurnDeps],
    model: str | None = None,
    url: str | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    """Clone a workflow into the project directory.

    Pass model for a supported model id (e.g. "pypsa-eur"), or url for an
    http(s) git URL, never both. Omit both for the app's default workflow.
    """
    return await clone_workflow_impl(ctx.deps, model, url, ref)


@effects.tool(
    core_toolset,
    touches=frozenset({"runs", "session", "project-contents"}),
    prepare=_project_present,
)
async def run_config(
    ctx: RunContext[TurnDeps], configfile: str, backend: str | None = None
) -> dict[str, Any]:
    """Dispatch a one-off run of a chosen workflow config.

    Pick configfile from the clone's config files: glob config/ and the root
    config YAMLs when exec is available, else use a path the user names.
    backend is a name from the backends listed in the context. Left out, the
    run uses the default.
    Returns a run reference immediately while the run executes in the
    background — never poll it; the session resumes on its own once the run
    settles.
    """
    return await run_config_impl(ctx.deps, configfile, backend)


@effects.tool(core_toolset, touches=frozenset({"session"}), prepare=_project_present)
async def monitor(
    ctx: RunContext[TurnDeps],
    subject_id: str,
    timeout: int | None = None,  # noqa: ASYNC109 seconds, wire field, not asyncio
) -> dict[str, Any]:
    """Arm a watch over a run or task this session did not itself start.

    Use it for a run or task id learned some other way, e.g. one the user
    names. A run or task this session dispatched itself already carries its
    own monitor, and the context above already lists every monitor currently
    armed, never call this for one of those. timeout is in seconds, and left
    out a task gets its default deadline and a run none. Ends the turn, the
    session resumes automatically once the watch fires.
    """
    return await monitor_impl(ctx.deps, subject_id, timeout)


@effects.tool(
    core_toolset, touches=frozenset({"workdir", "networks"}), prepare=_exec_enabled
)
async def run_python(ctx: RunContext[TurnDeps], script: str) -> dict[str, Any]:
    """Run a Python script in the project dir. Returns stdout, stderr and exit code."""
    return await run_python_impl(ctx.deps, script)


@effects.tool(
    core_toolset, touches=frozenset({"workdir", "networks"}), prepare=_exec_enabled
)
async def run_shell(ctx: RunContext[TurnDeps], command: str) -> dict[str, Any]:
    """Run a shell command in the project dir. Returns stdout, stderr and exit code."""
    return await run_shell_impl(ctx.deps, command)


@effects.tool(
    core_toolset,
    touches=frozenset({"runs", "session", "project-contents"}),
    prepare=_exec_enabled,
)
async def snakemake(
    ctx: RunContext[TurnDeps],
    targets: list[str] | None = None,
    configfile: str | None = None,
    extra_args: list[str] | None = None,
    execute: bool = False,  # noqa: FBT001, FBT002 pydantic-ai tool schema, exposed to the model
    backend: str | None = None,
) -> dict[str, Any]:
    """Dry-run or dispatch a snakemake workflow in the session's project.

    With execute False it runs a local dry-run and returns stdout, stderr and
    exit code. With execute True it dispatches the run through the app and
    returns a run reference immediately while the run continues in the background.
    extra_args are extra snakemake CLI args. Repeated --set-resources,
    --set-threads, --set-scatter, --set-resource-scopes and --config merge per
    key, the last value per key wins, and on a real run the backend's defaults
    apply underneath. --cores and --jobs tune the run within the backend's
    allocation. Destructive or state-faking flags (--unlock, --delete-*-output,
    --cleanup-*, --touch, --dry-run/-n, --directory) are refused everywhere.
    --profile, --workflow-profile, --executor, --configfile and --logger are
    set by the app and refused too; pass a config file through configfile.
    backend is a name from the backends listed in the context, used only with
    execute True. Left out, the run uses the default.
    """
    return await snakemake_impl(
        ctx.deps, targets, configfile, extra_args, execute=execute, backend=backend
    )


@effects.tool(core_toolset, touches=frozenset(), prepare=_exec_enabled)
async def get_run_status(
    ctx: RunContext[TurnDeps],
    run_id: str,
    log_lines: Annotated[int, Field(ge=0, le=200)] = 0,
) -> dict[str, Any]:
    """Fetch the status of a dispatched run by its id.

    A failed run lists every failed job's exception and traceback. A live run
    also lists its running and recent jobs. `log_lines` (0-200) adds the
    console tail. A watched live run allows one read per turn.
    """
    return await get_run_status_impl(ctx.deps, run_id, log_lines=log_lines)


@effects.tool(core_toolset, touches=frozenset(), prepare=_exec_enabled)
async def cancel_run(ctx: RunContext[TurnDeps], run_id: str) -> dict[str, Any]:
    """Cancel a run you started in this session by its id.

    Refused for a run the user or another session started. A run that already
    finished answers `cancelled: false` with its status. A run a worker holds
    answers `cancelling: true` and settles CANCELLED within a monitor tick plus
    the pull.
    """
    return await cancel_run_impl(ctx.deps, run_id)


@effects.tool(core_toolset, touches=frozenset(), prepare=_exec_enabled)
async def read_file(ctx: RunContext[TurnDeps], path: str) -> str:
    """Read a file from the project dir. The path is relative to its root."""
    return await read_file_impl(ctx.deps, path)


@effects.tool(core_toolset, touches=frozenset({"workdir"}), prepare=_exec_enabled)
async def write_file(
    ctx: RunContext[TurnDeps], path: str, content: str
) -> dict[str, Any]:
    """Write a file in the project dir. The path is relative to its root."""
    return await write_file_impl(ctx.deps, path, content)


@effects.tool(core_toolset, touches=frozenset({"workdir"}), prepare=_exec_enabled)
async def edit_file(
    ctx: RunContext[TurnDeps], path: str, old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace one exact, unique occurrence of old_string in a project-dir file."""
    return await edit_file_impl(ctx.deps, path, old_string, new_string)


# Last in the module so the gate covers every registration above.
effects.verify_touches(
    _every_tool_name()
    | toolset_tool_names(skill_toolset)
    | set().union(
        *(
            toolset_tool_names(toolset)
            for spec in REGISTRY.values()
            for toolset in spec.agent.toolsets
        )
    )
)
