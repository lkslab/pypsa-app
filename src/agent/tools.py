"""The assistant agent and its tools.

Most tools call the pypsa-app API. The exec tools additionally run commands
through the executor seam inside the session's project directory, and are hidden
unless the turn carries both an exec config and a project. clone_workflow and
list_workflow_configs are the exceptions, since they only call the app's own
back channel, not unconfined exec, so they are hidden only for lack of a
project.

`TOOLSETS` maps every `TOOLSET_NAMES` entry to its toolset object. `_visible`
is the one gate every toolset is wrapped in, folding the halt check and the
active agent's own tool list into a single filter, so a toolset's tools show
up only for an agent whose context-tree config names it. Instructions are
composed from the packaged context tree (`agent.context.TREE`) instead of a
Python string constant. `agent_instructions` renders the active agent's root
prose plus body and the list of agents the user can switch to,
`project_instructions` and `monitor_notice` render the tree's fragments
around the values only code has (paths, workflow urls, monitor state). The
tree's skills reach the model as pydantic-ai deferred capabilities
(`agent.context.skill_capabilities`), so a skill's body arrives only once the
model calls `load_capability`. The packaged tree ships no skill, so that list
is empty and no `load_capability` tool appears here.
"""

import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import httpx
from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import AbstractToolset, FunctionToolset, WrapperToolset

from agent.artifact_tools import artifact_toolset
from agent.baseline_tools import baseline_toolset
from agent.bundle_tools import bundle_toolset
from agent.check_tools import check_toolset
from agent.context import (
    LOAD_TOOL_NAME,
    TOOLSET_NAMES,
    TREE,
    ContextTree,
    skill_capabilities,
)
from agent.deps import TurnDeps, back_channel_error, halt_turn, json_dict, json_list
from agent.deps import headers as _headers
from agent.errors import ErrorCode
from agent.executor import ExecResult, ExecutorError, JobClass, stage_path
from agent.figure_tools import figure_toolset
from agent.knowledge import Model
from agent.knowledge_tools import knowledge_toolset
from agent.plot_tools import plot_toolset
from agent.policy_tools import policy_toolset
from agent.project_dir import WORKFLOW_CLONE_TASK_NAME as _WORKFLOW_CLONE_TASK_NAME
from agent.project_dir import exec_enabled as _exec_enabled
from agent.project_dir import open_verified as _open_verified
from agent.project_dir import project_dir_path as _project_dir_path
from agent.project_dir import project_present as _project_present
from agent.project_dir import require_project_dir as _require_project_dir
from agent.project_dir import safe_path as _safe_path
from agent.project_dir import safe_write_path as _safe_write_path
from agent.project_dir import workflow_not_ready
from agent.schemas import ArmedMonitor, ExecConfig, MonitorContext
from agent.subagents import dispatch_toolset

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
    "dispatch": dispatch_toolset,
    "artifact": artifact_toolset,
    "baseline": baseline_toolset,
    "bundle": bundle_toolset,
    "check": check_toolset,
}

if TOOLSETS.keys() != TOOLSET_NAMES:
    msg = (
        f"TOOLSETS' keys {sorted(TOOLSETS)} do not match "
        f"TOOLSET_NAMES {sorted(TOOLSET_NAMES)}"
    )
    raise RuntimeError(msg)


def _function_toolset_tool_names(toolset: AbstractToolset[TurnDeps]) -> set[str]:
    """Every tool name a `FunctionToolset`, possibly wrapped, actually holds.

    Unwraps a `WrapperToolset` chain (e.g. `dispatch_toolset`'s own
    `.filtered()` wrapper) down to the underlying `FunctionToolset`.
    """
    if isinstance(toolset, FunctionToolset):
        return set(toolset.tools)
    if isinstance(toolset, WrapperToolset):
        return _function_toolset_tool_names(toolset.wrapped)
    return set()


def _every_tool_name() -> set[str]:
    names: set[str] = set()
    for toolset in TOOLSETS.values():
        names |= _function_toolset_tool_names(toolset)
    return names


if LOAD_TOOL_NAME in _every_tool_name():
    msg = f"a tool is named {LOAD_TOOL_NAME!r}, pydantic-ai's reserved load-tool name"
    raise RuntimeError(msg)


def _visible(
    name: str,
) -> Callable[[RunContext[TurnDeps], ToolDefinition], Awaitable[bool]]:
    """The gate every `TOOLSETS` entry is wrapped in.

    True once a turn has not halted and the active agent's context-tree
    config names `name` among its `tools`. Folds in the old `_tools_available`
    halt check, so a toolset carries exactly one filter instead of two.
    """

    async def visible(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:
        del tool_def
        return (
            ctx.deps.halt is None and name in TREE.primary(ctx.deps.active_agent).tools
        )

    return visible


agent: Agent[TurnDeps, str] = Agent(
    deps_type=TurnDeps,
    instructions=None,
    toolsets=[ts.filtered(_visible(name)) for name, ts in TOOLSETS.items()],
    capabilities=skill_capabilities(TREE),
)


def switch_options(tree: ContextTree) -> str:
    """One line per primary agent the user can switch a session to."""
    lines = ["Agents the user can switch to:"]
    lines += [f"- {spec.name}: {spec.description}" for spec in tree.primaries()]
    return "\n".join(lines)


@agent.instructions
def agent_instructions(ctx: RunContext[TurnDeps]) -> str:
    """The active agent's root prose plus its own body, then the switch list.

    Registered first, so the root and the active agent's body lead every
    request, ahead of the project, session and monitor instructions below.
    """
    spec = TREE.primary(ctx.deps.active_agent)
    return f"{TREE.prompt(spec)}\n{switch_options(TREE)}"


@core_toolset.tool
async def list_networks(ctx: RunContext[TurnDeps]) -> list[dict[str, Any]]:
    """List the user's energy system networks with their ids and names."""
    response = await ctx.deps.http.get(
        f"{ctx.deps.app_base_url}/api/v1/agent/networks", headers=_headers(ctx.deps)
    )
    response.raise_for_status()
    return json_list(response)


@core_toolset.tool(prepare=_project_present)
async def query_network(
    ctx: RunContext[TurnDeps], network: str, sql: str
) -> dict[str, Any]:
    """Run a read-only SQL SELECT against a network's record.

    Call this before quoting any number from a network in prose: it is the
    same record the report page itself draws from. network is the network's
    id from list_networks.
    """
    try:
        response = await ctx.deps.http.post(
            f"{ctx.deps.app_base_url}/api/v1/agent/networks/{network}/query",
            headers=_headers(ctx.deps),
            json={"sql": sql},
        )
    except httpx.HTTPError as e:
        msg = f"Could not query the network: {e}"
        raise ModelRetry(msg) from e
    if not response.is_success:
        raise ModelRetry(back_channel_error(response))
    return json_dict(response)


@agent.instructions
def project_instructions(ctx: RunContext[TurnDeps]) -> str:
    """Tell the model about the session's project working tree.

    The working-directory and clone guidance applies whenever a project
    exists, exec on or off, since clone_workflow only queues an app-owned
    clone. The code-execution workflow lines (dispatch, promote,
    attach_figure, the figure guide) only apply when the turn also carries
    an exec config. The study agent's own body (`agents/study.md`) carries
    the .pypsa-app/ artifact-tools clause instead.
    """
    deps = ctx.deps
    if deps.project is None:
        return ""
    root = _project_dir_path(deps.project)
    workflow = deps.project.workflow_url
    checkout = (
        TREE.render("checkout", workflow=workflow)
        if workflow
        else TREE.render("no-checkout")
    )
    project_context = TREE.render("project", root=str(root), checkout=checkout)
    empty_clause = TREE.render("empty-directory")
    text = f"{project_context} {empty_clause}"
    if deps.exec_config is None:
        return f"{text}\n\n{TREE.render('exec-disabled')}"
    return f"{text}\n\n{TREE.render('exec-workflow')}\n\n{TREE.render('figure-guide')}"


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


@agent.instructions
def monitor_instructions(ctx: RunContext[TurnDeps]) -> str:
    """The consultant-side wiring for `monitor_notice`, see it for the wording."""
    return monitor_notice(ctx.deps)


def _check_scope(
    target: Path, root: Path, scope: tuple[str, ...], *, kind: Literal["read", "write"]
) -> None:
    """Reject `target` outside a subagent's scope. Empty scope is unrestricted.

    `target` is already resolved (by `_safe_path` or `_safe_write_path`);
    this is the one place
    that relativizes it against `root` for the scope check, instead of each
    call site repeating the expression.
    """
    if not scope:
        return
    path = target.relative_to(root.resolve()).as_posix()
    prefixes = tuple(p.rstrip("/") for p in scope)
    if any(path == prefix or path.startswith(f"{prefix}/") for prefix in prefixes):
        return
    granted = ", ".join(f"{prefix}/" for prefix in prefixes)
    msg = f"Path {path!r} is outside this subagent's {kind} scope (granted: {granted})."
    raise ModelRetry(msg)


def _exec_result(result: ExecResult) -> dict[str, Any]:
    return result.model_dump()


async def _run_exec(
    deps: TurnDeps,
    exec_config: ExecConfig,
    argv: list[str],
    root: Path,
    *,
    timeout: int | None = None,  # noqa: ASYNC109 asyncio, not trio/anyio
    job: JobClass = "tool",
    stage: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Run one exec-tool command, reporting an `ExecutorError` as `{"error": ...}`.

    `timeout` defaults to the tool-call timeout. The dry-run job class passes
    its own (`exec_config.dryrun_timeout`) instead. The project's network
    records (if any) are mounted read-only for every call, so a script can
    read them without the model ever building a `pypsa.Network` itself.
    """
    readonly_paths = deps.project.record_paths() if deps.project is not None else []
    try:
        result = await deps.executor.run(
            argv,
            root,
            timeout if timeout is not None else exec_config.timeout,
            exec_config.output_cap,
            job=job,
            readonly_paths=readonly_paths,
            stage=stage,
        )
    except ExecutorError as e:
        return {"error": e.detail}
    return _exec_result(result)


# Re-exported for this module's other call sites. Canonical helper lives in
# agent.deps beside headers().
_back_channel_error = back_channel_error


def _error_code(response: httpx.Response) -> ErrorCode | None:
    """The refusal's `code`, None for a success or an uncoded refusal."""
    if response.is_success:
        return None
    try:
        body = response.json()
    except ValueError:
        return None
    code = body.get("code") if isinstance(body, dict) else None
    try:
        return ErrorCode(str(code))
    except ValueError:
        return None


async def clone_workflow_impl(
    deps: TurnDeps,
    model: Model | None = None,
    url: str | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    """Clone the project's workflow through the app, in the background."""
    if model is not None and url is not None:
        return {"error": "pass model or url, not both"}
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/workflow",
            headers=_headers(deps),
            json={"workflow": model or url, "ref": ref},
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not clone the workflow: {e}"}
    if response.is_success:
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
    code = _error_code(response)
    if code == ErrorCode.WORKFLOW_READY:
        return {"status": "ready"}
    if code == ErrorCode.WORKFLOW_NOT_READY:
        return await workflow_not_ready(deps)
    return {"error": _back_channel_error(response)}


async def list_workflow_configs_impl(deps: TurnDeps) -> dict[str, Any]:
    """List the config files that exist in the project's cloned workflow."""
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/workflow-configs",
            headers=_headers(deps),
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not list workflow configs: {e}"}
    if response.is_success:
        return json_dict(response)
    if _error_code(response) == ErrorCode.WORKFLOW_NOT_READY:
        return await workflow_not_ready(deps)
    return {"error": _back_channel_error(response)}


async def activate_agent_impl(deps: TurnDeps, agent: str) -> dict[str, Any]:
    """Turn on a different agent for the rest of the session through the app."""
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/activate-agent",
            headers=_headers(deps),
            json={"agent": agent},
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not activate the agent: {e}"}
    if response.is_success:
        return json_dict(response)
    return {"error": _back_channel_error(response)}


async def _dispatch_run(
    deps: TurnDeps,
    configfile: str | None,
    targets: list[str] | None = None,
    extra_args: list[str] | None = None,
) -> dict[str, Any]:
    """POST a run dispatch through the app's back channel.

    Shared by `snakemake_impl`'s execute branch and `run_config_impl`, the
    two tools that actually dispatch a run rather than just dry-run or
    inspect one.
    """
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/runs",
            headers=_headers(deps),
            json={
                "configfile": configfile,
                "targets": targets,
                "snakemake_args": extra_args,
                "backend_id": None,
            },
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not dispatch the run: {e}"}
    if response.is_success:
        body = json_dict(response)
        halt_turn(deps, f"monitor {body['monitor_id']} armed on run {body['name']}")
        return body
    if _error_code(response) == ErrorCode.WORKFLOW_NOT_READY:
        return await workflow_not_ready(deps)
    return {"error": _back_channel_error(response)}


async def snakemake_impl(
    deps: TurnDeps,
    targets: list[str] | None = None,
    configfile: str | None = None,
    extra_args: list[str] | None = None,
    *,
    execute: bool = False,
) -> dict[str, Any]:
    """Dry-run snakemake locally, or dispatch a real run through the app."""
    if not execute:
        exec_config, root = await _require_project_dir(deps)
        # -n is owned by the tool and prepended, so a bare no-dry-run call is
        # impossible. Run through pixi so the dry-run resolves the project's
        # own pixi.lock environment.
        argv = (
            ["pixi", "run", "snakemake", "-n"]
            + (["--configfile", configfile] if configfile else [])
            + (extra_args or [])
            + (targets or [])
        )
        return await _run_exec(
            deps,
            exec_config,
            argv,
            root,
            timeout=exec_config.dryrun_timeout,
            job="dryrun",
        )
    return await _dispatch_run(
        deps, configfile=configfile, targets=targets, extra_args=extra_args
    )


# A run past one of these never moves again, so a monitor watching it has
# either already fired or never will.
_TERMINAL_RUN_STATUSES = frozenset({"COMPLETED", "FAILED", "CANCELLED", "CRASHED"})


async def get_run_status_impl(deps: TurnDeps, run_id: str) -> dict[str, Any]:
    """Fetch a dispatched run's status through the app.

    A non-terminal status on a run `deps.monitors` already watches halts the
    turn instead of returning, so the model never polls a monitored run
    itself. A non-terminal status on an unmonitored run adds a hint to call
    `monitor` instead of halting, since nothing is watching it yet.
    """
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/runs/{run_id}",
            headers=_headers(deps),
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not fetch run status: {e}"}
    if not response.is_success:
        return {"error": _back_channel_error(response)}
    body = json_dict(response)
    if body.get("status") not in _TERMINAL_RUN_STATUSES:
        server_run_id = body.get("run_id", run_id)
        armed = deps.monitors.armed if deps.monitors is not None else []
        monitor = next(
            (m for m in armed if m.kind == "run" and m.subject_id == server_run_id),
            None,
        )
        if monitor is not None:
            halt_turn(deps, f"monitor {monitor.id} armed on run {monitor.name}")
        else:
            body["hint"] = f"call monitor({server_run_id}) to be woken when it settles"
    return body


async def run_config_impl(deps: TurnDeps, configfile: str) -> dict[str, Any]:
    """Dispatch a one-off run of a chosen config through the app, run-and-view only."""
    return await _dispatch_run(deps, configfile=configfile)


async def monitor_impl(
    deps: TurnDeps,
    subject_id: str,
    timeout: int | None = None,  # noqa: ASYNC109 seconds, wire field, not asyncio
) -> dict[str, Any]:
    """Arm an explicit watch over a run or task through the app."""
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/monitors",
            headers=_headers(deps),
            json={"subject_id": subject_id, "timeout": timeout},
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not arm the monitor: {e}"}
    if response.is_success:
        body = json_dict(response)
        halt_turn(deps, f"monitor {body['id']} armed on {body['kind']} {body['name']}")
        return body
    return {"error": _back_channel_error(response)}


async def run_python_impl(deps: TurnDeps, script: str) -> dict[str, Any]:
    """Run a Python script, staged through the executor into the project dir.

    Nothing is written by this process. Under the microVM runtime the script
    lands in the guest's throwaway `.pypsa-app` shadow, under the local
    backing the executor removes its temp file after the call.
    """
    exec_config, root = await _require_project_dir(deps)
    script_rel = stage_path(".py")
    return await _run_exec(
        deps,
        exec_config,
        [exec_config.python, str(root / script_rel)],
        root,
        stage={script_rel: script},
    )


# split on whitespace and shell separators so snakemake matches as a whole token
_SHELL_TOKENS = re.compile(r"[\s;&|()<>]+")
_DRY_RUN_FLAGS = frozenset(
    {
        "-n",
        "--dry-run",
        "--dryrun",
        "--lint",
        "--dag",
        "--unlock",
        "--version",
        "--help",
    }
)


def _is_foreground_snakemake(command: str) -> bool:
    """True when the command runs snakemake without a dry-run-class flag."""
    tokens = _SHELL_TOKENS.split(command)
    # Match on the token's filename so a path-qualified snakemake is caught too.
    if not any(PurePosixPath(t).name == "snakemake" for t in tokens):
        return False
    return not any(
        token in _DRY_RUN_FLAGS or token.startswith("--list") for token in tokens
    )


async def run_shell_impl(deps: TurnDeps, command: str) -> dict[str, Any]:
    """Run a shell command with the project dir as working directory."""
    exec_config, root = await _require_project_dir(deps)
    if _is_foreground_snakemake(command):
        return {
            "error": "Refusing to run a full snakemake workflow in the shell. Use the "
            "snakemake tool (execute=True to dispatch, or execute=False for a dry-run)."
        }
    return await _run_exec(deps, exec_config, ["/bin/sh", "-c", command], root)


async def read_file_impl(
    deps: TurnDeps, path: str, *, scope: tuple[str, ...] = ()
) -> str:
    """Read a project-dir file, capped at the configured output size.

    `scope` restricts the path to a set of prefixes (a subagent grant).
    Empty means unrestricted.
    """
    exec_config, root = await _require_project_dir(deps)
    target = _safe_path(root, path)
    _check_scope(target, root, scope, kind="read")
    cap = exec_config.output_cap
    try:
        # read one byte past the cap so a huge artifact never goes fully resident
        with _open_verified(target) as handle:
            data = handle.read(cap + 1)
    except OSError as e:
        msg = f"Could not read {path!r}: {e}"
        raise ModelRetry(msg) from e
    if len(data) > cap:
        return data[:cap].decode(errors="replace") + "...[truncated]"
    return data.decode(errors="replace")


async def _write_through_executor(
    deps: TurnDeps, root: Path, target: Path, content: str
) -> None:
    """The one write path both write tools share, handing the resolved target
    to the executor, which owns where (and whether) it lands.

    Under the microVM runtime this means through the VM and its mount table.
    A refusal comes back as a `ModelRetry` naming the path, so the model
    picks a different path instead of retrying blindly.
    """
    rel = target.relative_to(root.resolve()).as_posix()  # noqa: ASYNC240 single cheap local-FS resolve
    try:
        await deps.executor.write_text(rel, content, root)
    except ExecutorError as e:
        raise ModelRetry(e.detail) from e


async def write_file_impl(
    deps: TurnDeps, path: str, content: str, *, scope: tuple[str, ...] = ()
) -> dict[str, Any]:
    """Write a project-dir file, creating parent directories inside it.

    `scope` restricts the path to a set of prefixes (a subagent grant).
    Empty means unrestricted.
    """
    _, root = await _require_project_dir(deps)
    target = _safe_write_path(root, path)
    _check_scope(target, root, scope, kind="write")
    await _write_through_executor(deps, root, target, content)
    return {"path": path, "bytes_written": len(content.encode())}


async def edit_file_impl(
    deps: TurnDeps,
    path: str,
    old_string: str,
    new_string: str,
    *,
    scope: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Replace the single occurrence of old_string in a project-dir file.

    `scope` restricts the path to a set of prefixes (a subagent grant).
    Empty means unrestricted.
    """
    _, root = await _require_project_dir(deps)
    target = _safe_write_path(root, path)
    _check_scope(target, root, scope, kind="write")
    try:
        with _open_verified(target) as handle:
            content = handle.read().decode()
    except OSError as e:
        msg = f"Could not read {path!r}: {e}"
        raise ModelRetry(msg) from e
    count = content.count(old_string)
    if count == 0:
        msg = f"old_string not found in {path}"
        raise ModelRetry(msg)
    if count > 1:
        msg = f"old_string is not unique in {path} ({count} matches), add more context"
        raise ModelRetry(msg)
    await _write_through_executor(
        deps, root, target, content.replace(old_string, new_string)
    )
    return {"path": path, "replacements": 1}


async def promote_network_impl(
    deps: TurnDeps, path: str, run_id: str | None = None
) -> dict[str, Any]:
    """Promote a produced network file into a project network through the app."""
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/networks/promote",
            headers=_headers(deps),
            json={"path": path, "run_id": run_id},
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not promote the network: {e}"}
    if response.is_success:
        return json_dict(response)
    return {"error": _back_channel_error(response)}


@core_toolset.tool
async def read_report(ctx: RunContext[TurnDeps]) -> dict[str, Any]:
    """Read the session's bound report, its markdown and the `updated_at`
    token save_report needs to save over it, or {"error": "No report yet"}
    before the session's first save.
    """
    try:
        response = await ctx.deps.http.get(
            f"{ctx.deps.app_base_url}/api/v1/agent/reports",
            headers=_headers(ctx.deps),
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not read the report: {e}"}
    if response.status_code == HTTPStatus.NOT_FOUND:
        return {"error": "No report yet"}
    if response.is_success:
        return json_dict(response)
    return {"error": _back_channel_error(response)}


@core_toolset.tool
async def save_report(
    ctx: RunContext[TurnDeps],
    markdown: str,
    updated_at: str | None = None,
    name: str | None = None,
) -> dict[str, Any]:
    """Save the session's whole report, replacing its markdown.

    Pass the `updated_at` token `read_report` or the previous save returned.
    A stale or missing token, once the report already exists, returns
    {"error": ..., "current": {...}} instead of overwriting it -- merge your
    change into `current["markdown"]` and retry with `current["updated_at"]`.
    `name` only renames, omit it to keep the report's current name.

    Code the reader should be able to rerun goes in a ```{python} cell, since
    a plain ```python fence only displays code. A cell's output comes from the
    reader running the report, so never paste output into the markdown.
    """
    try:
        response = await ctx.deps.http.post(
            f"{ctx.deps.app_base_url}/api/v1/agent/reports",
            headers=_headers(ctx.deps),
            json={"markdown": markdown, "updated_at": updated_at, "name": name},
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not save the report: {e}"}
    if _error_code(response) == ErrorCode.REPORT_CONFLICT:
        body = json_dict(response)
        return {"error": body["detail"], "current": body["current"]}
    if response.is_success:
        return json_dict(response)
    return {"error": _back_channel_error(response)}


@core_toolset.tool
async def activate_agent(ctx: RunContext[TurnDeps], agent: str) -> dict[str, Any]:
    """Turn on a different agent (e.g. `study`) for the rest of the session.

    Call this ONLY after the user has confirmed they want the guided study,
    never on your own initiative from a suggestion you made in prose. It
    takes effect starting the next turn.
    """
    return await activate_agent_impl(ctx.deps, agent)


@core_toolset.tool(prepare=_project_present)
async def clone_workflow(
    ctx: RunContext[TurnDeps],
    model: Model | None = None,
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

    Reads the actual clone, not the knowledge base's shipped baseline
    fixtures, so this is what to use to find a real configfile to pass to
    snakemake here (e.g. config/test/config.validator.yaml) — use this
    instead of list_baseline_variants to answer "what can I run here".
    """
    return await list_workflow_configs_impl(ctx.deps)


@core_toolset.tool(prepare=_project_present)
async def run_config(ctx: RunContext[TurnDeps], configfile: str) -> dict[str, Any]:
    """Dispatch a one-off run of a chosen workflow config through the app.

    Pick configfile from list_workflow_configs. Returns a run reference
    immediately while the run executes in the background — never poll it;
    the session resumes on its own once the run settles.
    """
    return await run_config_impl(ctx.deps, configfile)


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


@core_toolset.tool(prepare=_exec_enabled)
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
) -> dict[str, Any]:
    """Dry-run or dispatch a snakemake workflow in the session's project.

    With execute False it runs a local dry-run and returns stdout, stderr and
    exit code. With execute True it dispatches the run through the app and
    returns a run reference immediately while the run continues in the background.
    """
    return await snakemake_impl(
        ctx.deps, targets, configfile, extra_args, execute=execute
    )


@core_toolset.tool(prepare=_exec_enabled)
async def get_run_status(ctx: RunContext[TurnDeps], run_id: str) -> dict[str, Any]:
    """Fetch the status of a dispatched run by its id.

    A failed run lists every failed job's exception and traceback.
    """
    return await get_run_status_impl(ctx.deps, run_id)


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
