"""The assistant agent and its tools.

Most tools call the pypsa-app API. The exec tools additionally run commands
through the executor seam inside the session's project directory, and are hidden
unless the turn carries both an exec config and a project. clone_workflow and
list_workflow_configs are the exceptions, since they only call the app's own
back channel, not unconfined exec, so they are hidden only for lack of a
project.

`TOOLSETS` maps every `TOOLSET_NAMES` entry to its toolset object. `_visible`
is the one gate every toolset is wrapped in, folding the halt check and the
toolsets in effect (the primary's own plus those of every loaded skill) into a
single filter. Instructions are composed from the packaged context tree
(`agent.context.TREE`) instead of a Python string constant.
`agent_instructions` renders the primary's root prose plus the skill catalog,
`skill_instructions` the body of each loaded skill, and
`project_instructions` and `monitor_notice` render the tree's fragments around
the values only code has (paths, workflow urls, monitor state). The `load_skill`
tool (`agent.skill_tools`) adds a skill to the turn, behind a halt-only gate.
"""

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Annotated, Any, Literal

from pydantic import Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import AbstractToolset, FunctionToolset

from agent.artifact_tools import artifact_toolset
from agent.back_channel import WORKFLOW_CLONE_TASK_NAME as _WORKFLOW_CLONE_TASK_NAME
from agent.back_channel import (
    BackChannelError,
    BackChannelRefusal,
    back_channel,
    error_result,
    project_path,
    send,
)
from agent.bundle_tools import bundle_toolset
from agent.check_tools import check_toolset
from agent.context import TOOLSET_NAMES, TREE
from agent.deps import TurnDeps, halt_turn, json_dict, json_list
from agent.exec_tools import (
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
from agent.figure_tools import figure_toolset
from agent.knowledge_tools import knowledge_toolset
from agent.plot_tools import plot_toolset
from agent.policy_tools import policy_toolset
from agent.project_dir import exec_enabled as _exec_enabled
from agent.project_dir import project_dir_path as _project_dir_path
from agent.project_dir import project_present as _project_present
from agent.project_dir import results_ready as _results_ready
from agent.project_dir import study_loaded as _study_loaded
from agent.runs_tools import runs_toolset
from agent.skill_tools import skill_toolset, toolsets_in_effect
from agent.subagents import (
    DELEGATING_TOOL_NAMES,
    REGISTRY,
    toolset_tool_names,
    verify_registry,
)
from agent_contract.errors import ErrorCode
from agent_contract.schemas import ArmedMonitor, BackendInfo, MonitorContext
from agent_contract.skills import LOAD_TOOL_NAME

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
    "plot": plot_toolset,
    "figure": figure_toolset,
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

    Registered first, so the prefix stays byte-stable: every skill is listed
    on every request, loaded or not.
    """
    del ctx
    lines = [TREE.render("skill-catalog")]
    lines += [f"- {skill.name}: {skill.description}" for skill in TREE.skills]
    return f"{TREE.prompt(TREE.default)}\n" + "\n".join(lines)


@core_toolset.tool
async def list_networks(
    ctx: RunContext[TurnDeps],
) -> list[dict[str, Any]] | dict[str, Any]:
    """List the user's energy system networks with their ids and names."""
    try:
        return json_list(await send(ctx.deps, "GET", "/agent/networks"))
    except BackChannelError as e:
        return await error_result(ctx.deps, e)


@core_toolset.tool(prepare=_project_present)
async def query_network(
    ctx: RunContext[TurnDeps], network: str, sql: str
) -> dict[str, Any]:
    """Run a read-only SQL SELECT against a network's record.

    Use it for raw attributes and topology: component tables, time series,
    which bus a unit sits on. For anything the `statistics` tool covers --
    capacities, costs, energy, curtailment, prices, revenue -- call that
    instead of aggregating by hand. Call one of the two before quoting any
    number from a network in prose: both read the same record the report
    page draws from. network is the network's id from list_networks.
    """
    return await back_channel(
        ctx.deps, "POST", f"/agent/networks/{network}/query", json={"sql": sql}
    )


# Rows of a statistics table the model sees; the back channel sends no more
# (`AGENT_ROWS`), and `total_rows` counts the rest.
STATISTICS_ROW_CAP = 200


def _statistics_body(
    networks: list[str],
    metric: str,
    options: dict[str, Any],
) -> dict[str, Any]:
    """The `StatisticsQuery` body, leaving out whatever the model left unset."""
    filter_keys = ("carrier", "bus_carrier", "at_port", "components")
    filters = {k: options[k] for k in filter_keys if options.get(k) is not None}
    body: dict[str, Any] = {"metric": metric, "networks": networks}
    if filters:
        body["filters"] = filters
    if options.get("groupby") is not None:
        body["groupby"] = options["groupby"]  # false keeps every asset
    body |= {
        key: value
        for key, value in options.items()
        if key not in {*filter_keys, "groupby"}
        and value is not None
        and value is not False
    }
    return body


def _statistics_view(table: dict[str, Any]) -> dict[str, Any]:
    """What the model sees of a statistics table: the first rows, in full."""
    columns: dict[str, list[Any]] = table["columns"]
    total: int = table["total_rows"]
    return {
        "metric": table["metric"],
        "unit": table["unit"],
        "columns": list(columns),
        "rows": [
            [columns[name][i] for name in columns]
            for i in range(min(len(columns.get("value", [])), STATISTICS_ROW_CAP))
        ],
        "total_rows": total,
        "truncated": total > STATISTICS_ROW_CAP,
    }


async def statistics_impl(
    deps: TurnDeps,
    networks: list[str],
    metric: str,
    **options: Any,
) -> dict[str, Any]:
    """Post a statistics query through the back channel, rows capped."""
    body = _statistics_body(networks, metric, options)
    result = await back_channel(deps, "POST", "/agent/statistics", json=body)
    if "error" in result:
        return result
    return _statistics_view(result)


@core_toolset.tool(prepare=_project_present)
async def statistics(  # noqa: PLR0913 - one parameter per query option
    ctx: RunContext[TurnDeps],
    networks: list[str],
    metric: str,
    *,
    groupby: list[str] | Literal[False] | None = None,
    carrier: str | list[str] | None = None,
    bus_carrier: str | list[str] | None = None,
    at_port: int | list[int] | str | None = None,
    components: list[str] | None = None,
    groupby_time: str | None = None,
    step: str | None = None,
    storage: bool = False,
    cost_types: list[str] | None = None,
    direction: str | None = None,
    weighting: str | None = None,
) -> dict[str, Any]:
    """Compute an energy system statistic over one or several networks.

    The same engine as pypsa's n.statistics, with snapshot and period
    weightings applied, so quote it instead of summing by hand. networks are
    ids from list_networks (all in this project). Returns metric, unit,
    columns, rows (the first 200), total_rows and truncated; narrow with
    groupby or filters when truncated is true.

    metric is one of: system_cost, capex, installed_capex, expanded_capex,
    overnight_cost, fom, optimal_capacity, installed_capacity,
    expanded_capacity, opex, supply, withdrawal, transmission,
    energy_balance, curtailment, capacity_factor, revenue, market_value,
    prices.

    groupby names the grouping columns from bus, bus_carrier, carrier,
    country, location, name, sector, unit; omit it for the metric's default
    (usually carrier) and pass false to keep every asset. carrier,
    bus_carrier, at_port (a port number or "all") and components filter the
    assets. groupby_time is "sum", "mean" or "none" (one row per snapshot)
    and step is "M", "W", "D" or "snapshot"; neither applies to the capacity,
    capex, fom and overnight cost metrics. storage (capacity metrics), cost_types (opex,
    system_cost), direction (energy_balance: supply, withdrawal or both;
    revenue: input, output or both) and weighting (prices: "load" or
    "time") only apply to the metrics named. A refused option surfaces as a
    retry naming it.
    """
    return await statistics_impl(
        ctx.deps,
        networks,
        metric,
        groupby=groupby,
        carrier=carrier,
        bus_carrier=bus_carrier,
        at_port=at_port,
        components=components,
        groupby_time=groupby_time,
        step=step,
        storage=storage,
        cost_types=cost_types,
        direction=direction,
        weighting=weighting,
    )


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

    The working-directory and clone guidance applies whenever a project
    exists, exec on or off, since clone_workflow only queues an app-owned
    clone. The code-execution workflow lines (dispatch, promote,
    attach_figure, the figure guide) only apply when the turn also carries
    an exec config. The study skill's body (`skills/study/SKILL.md`) carries
    the .pypsa-app/ artifact-tools clause instead. The backends list shows
    only when there is a choice, exec on or off, since `run_config` needs
    no exec.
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
    if deps.exec_config is None:
        return f"{text}\n\n{TREE.render('exec-disabled')}"
    return f"{text}\n\n{TREE.render('exec-workflow')}\n\n{TREE.render('figure-guide')}"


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
    """Clone the project's workflow through the app, in the background."""
    if model is not None and url is not None:
        return {"error": "pass model or url, not both"}
    try:
        response = await send(
            deps, "POST", "/agent/workflow", json={"workflow": model or url, "ref": ref}
        )
    except BackChannelError as e:
        if e.code == ErrorCode.WORKFLOW_READY:
            return {"status": "ready"}
        return await error_result(deps, e)
    body = json_dict(response)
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
            name=_WORKFLOW_CLONE_TASK_NAME,
            started_at=datetime.now(tz=UTC).isoformat(),
        )
    )
    return body


async def list_workflow_configs_impl(deps: TurnDeps) -> dict[str, Any]:
    """List the config files that exist in the project's cloned workflow."""
    return await back_channel(deps, "GET", "/agent/workflow-configs")


async def monitor_impl(
    deps: TurnDeps,
    subject_id: str,
    timeout: int | None = None,  # noqa: ASYNC109 seconds, wire field, not asyncio
) -> dict[str, Any]:
    """Arm an explicit watch over a run or task through the app."""
    try:
        response = await send(
            deps,
            "POST",
            "/agent/monitors",
            json={"subject_id": subject_id, "timeout": timeout},
        )
    except BackChannelError as e:
        return await error_result(deps, e)
    body = json_dict(response)
    halt_turn(deps, f"monitor {body['id']} armed on {body['kind']} {body['name']}")
    return body


async def promote_network_impl(
    deps: TurnDeps, path: str, run_id: str | None = None
) -> dict[str, Any]:
    """Promote a produced network file into a project network through the app."""
    try:
        response = await send(
            deps,
            "POST",
            project_path(deps, "/promote"),
            json={"path": path, "run_id": run_id},
        )
    except BackChannelError as e:
        return await error_result(deps, e)
    body = json_dict(response)
    return {
        "network_id": body["id"],
        # Must match the ref grammar in backend/utils/refs.py.
        "ref": f':network{{id="{body["id"]}"}}',
        "name": body["name"] or "",
        "rename_note": body.get("rename_note"),
    }


@core_toolset.tool
async def read_report(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Read the session's bound report, its markdown and the `updated_at`
    token save_report needs to save over it, or {"error": "No report yet"}
    before the session's first save.
    """
    try:
        return await back_channel(ctx.deps, "GET", "/agent/reports", refusals=True)
    except BackChannelRefusal as e:
        if e.status == HTTPStatus.NOT_FOUND:
            return {"error": "No report yet"}
        return {"error": e.detail}


@core_toolset.tool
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
    reader running the report, so never paste output into the markdown. A cell
    loads a network as `pypsa.Network(networks["<name>"])`, never by path.
    """
    try:
        return await back_channel(
            ctx.deps,
            "POST",
            "/agent/reports",
            json={"markdown": markdown, "updated_at": updated_at},
            refusals=True,
        )
    except BackChannelRefusal as e:
        if e.code == ErrorCode.REPORT_CONFLICT:
            return {"error": e.detail, "current": e.body["current"]}
        return {"error": e.detail}


@core_toolset.tool
async def edit_report(
    ctx: RunContext[TurnDeps], old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace one snippet of the session's report with another.

    Quote `old_string` exactly from `read_report`'s markdown. It needs no
    `updated_at` token and applies to the report as it is now, so the user's
    saved edits survive. The snippet must be unique: a missing or repeated one
    returns {"error": ...}, so add surrounding context and retry. An empty
    `old_string` starts an empty report (or a session's first one) with
    `new_string`. A ```{python} cell loads a network as
    `pypsa.Network(networks["<name>"])`, never by path.
    """
    try:
        return await back_channel(
            ctx.deps,
            "POST",
            "/agent/reports/edit",
            json={"old_string": old_string, "new_string": new_string},
            refusals=True,
        )
    except BackChannelRefusal as e:
        return {"error": e.detail}


@core_toolset.tool(prepare=_project_present)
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


@core_toolset.tool(prepare=_project_present)
async def list_workflow_configs(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """List the config files that exist in the project's cloned workflow.

    Reads the actual clone, so this is what to use to find a real configfile
    to pass to snakemake here (e.g. config/test/config.validator.yaml) and to
    answer "what can I run here".
    """
    return await list_workflow_configs_impl(ctx.deps)


@core_toolset.tool(prepare=_project_present)
async def run_config(
    ctx: RunContext[TurnDeps], configfile: str, backend: str | None = None
) -> dict[str, Any]:
    """Dispatch a one-off run of a chosen workflow config through the app.

    Pick configfile from list_workflow_configs. backend is a name from the
    backends listed in the context. Left out, the run uses the default.
    Returns a run reference immediately while the run executes in the
    background — never poll it; the session resumes on its own once the run
    settles.
    """
    return await run_config_impl(ctx.deps, configfile, backend)


@core_toolset.tool(prepare=_project_present)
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


@core_toolset.tool(prepare=_results_ready)
async def promote_network(
    ctx: RunContext[TurnDeps], path: str, run_id: str | None = None
) -> dict[str, Any]:
    """Promote a produced network file (.nc, .h5 or .xlsx) into a saved network.

    The path is relative to the project directory. Pass run_id to record the run
    that produced it. Returns the created network's id and name.
    """
    return await promote_network_impl(ctx.deps, path, run_id)


@core_toolset.tool(prepare=_exec_enabled)
async def run_python(ctx: RunContext[TurnDeps], script: str) -> dict[str, Any]:
    """Run a Python script in the project dir. Returns stdout, stderr and exit code."""
    return await run_python_impl(ctx.deps, script)


@core_toolset.tool(prepare=_exec_enabled)
async def run_shell(ctx: RunContext[TurnDeps], command: str) -> dict[str, Any]:
    """Run a shell command in the project dir. Returns stdout, stderr and exit code."""
    return await run_shell_impl(ctx.deps, command)


@core_toolset.tool(prepare=_exec_enabled)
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


@core_toolset.tool(prepare=_exec_enabled)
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


@core_toolset.tool(prepare=_exec_enabled)
async def cancel_run(ctx: RunContext[TurnDeps], run_id: str) -> dict[str, Any]:
    """Cancel a run you started in this session by its id.

    Refused for a run the user or another session started. A run that already
    finished answers `cancelled: false` with its status.
    """
    return await cancel_run_impl(ctx.deps, run_id)


@core_toolset.tool(prepare=_exec_enabled)
async def read_file(ctx: RunContext[TurnDeps], path: str) -> str:
    """Read a file from the project dir. The path is relative to its root."""
    return await read_file_impl(ctx.deps, path)


@core_toolset.tool(prepare=_exec_enabled)
async def write_file(
    ctx: RunContext[TurnDeps], path: str, content: str
) -> dict[str, Any]:
    """Write a file in the project dir. The path is relative to its root."""
    return await write_file_impl(ctx.deps, path, content)


@core_toolset.tool(prepare=_exec_enabled)
async def edit_file(
    ctx: RunContext[TurnDeps], path: str, old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace one exact, unique occurrence of old_string in a project-dir file."""
    return await edit_file_impl(ctx.deps, path, old_string, new_string)
