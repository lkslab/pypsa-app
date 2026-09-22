"""The assistant agent and its tools.

Most tools call the pypsa-app API. The exec tools additionally run commands
through the executor seam inside the session's project directory, and are hidden
unless the turn carries both an exec config and a project. create_workspace and
list_workflow_configs are the exceptions, since they only call the app's own
back channel, not unsandboxed exec, so they are hidden only for lack of a
project.
"""

import logging
import re
import tempfile
from http import HTTPStatus
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import httpx
from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent.artifact_tools import artifact_toolset
from agent.baseline_tools import baseline_toolset
from agent.bundle_tools import bundle_toolset
from agent.check_tools import check_toolset
from agent.deps import TurnDeps, back_channel_error, halt_turn, json_dict, json_list
from agent.deps import headers as _headers
from agent.executor import ExecResult, ExecutorError, JobClass
from agent.figure_guide import FIGURE_GUIDE
from agent.interview import CONSULTANT, study_instructions
from agent.knowledge_tools import knowledge_toolset
from agent.policy_tools import policy_toolset
from agent.schemas import ExecConfig, ProjectDirInfo
from agent.skills import skill_descriptions, study_active
from agent.subagents import dispatch_toolset

logger = logging.getLogger(__name__)

INSTRUCTIONS = CONSULTANT + "\nSkills the user can activate:\n" + skill_descriptions()

# Per-turn ceiling on tool calls (loop.py wires this into UsageLimits), a
# backstop against a model stuck re-calling tools instead of ending its turn.
TOOL_CALL_BUDGET = 25

# The 409 detail the backend raises (project_workdir.py, workflow_configs.py)
# when a route needs the workflow checkout and it is not there yet.
_WORKSPACE_NOT_READY_DETAIL = "workspace not ready"

# The fixed name arm_monitor gives the workspace clone's own task monitor
# (backchannel/workspace.py), so a not-ready site can pick it out of
# deps.monitors.armed instead of treating any armed task monitor as it.
_WORKSPACE_CLONE_TASK_NAME = "workspace clone"

_EXEC_WORKFLOW_GUIDANCE = """\
Check `git status` and `git diff` first, the tree may carry edits from
earlier turns. A full workflow runs through the `snakemake` tool (dry-run
with execute=False, then execute=True to dispatch) or, for a one-off run of
a chosen config, the `run_config` tool; never the shell, where it is
rejected and would time out anyway. A dispatched run finishes later and the
conversation resumes automatically when it does, so never wait or poll for
it. After a failed run, diagnose
it, then prepare and dry-run-validate a fix, and wait for the user's
confirmation before redispatching. Once a run has solved a network,
`promote_network` turns its output file (.nc, .h5 or .xlsx) into a saved
network in the app. `attach_figure` shows a figure file from the project
directory in the chat: a `.json` file is a chart following the figure
guide below, a `.png`, `.svg` or `.html` file is shown as a static file.
"""


core_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def _tools_available(
    ctx: RunContext[TurnDeps],
    tool_def: ToolDefinition,  # noqa: ARG001 filter signature
) -> bool:
    """Hide every tool once a halt fires, for the rest of the turn.

    A tool that finds a pending or not-ready result on a monitored subject
    calls `halt_turn`, so the model gets exactly one more request (tools
    stripped) to write its message and the run ends there instead of
    polling.
    """
    return ctx.deps.halt is None


agent: Agent[TurnDeps, str] = Agent(
    deps_type=TurnDeps,
    instructions=INSTRUCTIONS,
    toolsets=[
        ts.filtered(_tools_available)
        for ts in (
            core_toolset,
            knowledge_toolset,
            policy_toolset,
            artifact_toolset,
            baseline_toolset,
            bundle_toolset,
            check_toolset,
            dispatch_toolset,
        )
    ],
)


@core_toolset.tool
async def list_networks(ctx: RunContext[TurnDeps]) -> list[dict[str, Any]]:
    """List the user's energy system networks with their ids and names."""
    response = await ctx.deps.http.get(
        f"{ctx.deps.app_base_url}/api/v1/agent/networks", headers=_headers(ctx.deps)
    )
    response.raise_for_status()
    return json_list(response)


async def _exec_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the exec tools unless the turn has an exec config and a project."""
    deps = ctx.deps
    active = deps.exec_config is not None and deps.project is not None
    return tool_def if active else None


async def _project_present(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide create_workspace, list_workflow_configs and run_config unless the
    turn has a project.

    Unlike the other exec tools, all three only reach the app's own back
    channel (a queued Prefect git clone, a config listing, or a run dispatch
    over it), so none needs an exec config to be safe to expose. run_config
    is available in light mode as well as study.
    """
    return tool_def if ctx.deps.project is not None else None


@agent.instructions
def project_instructions(ctx: RunContext[TurnDeps]) -> str:
    """Tell the model about the session's project working tree.

    The working-directory and clone guidance applies whenever a project
    exists, exec on or off, since create_workspace only queues an app-owned
    clone. The code-execution workflow lines (dispatch, promote,
    attach_figure, the figure guide) only apply when the turn also carries
    an exec config, light mode or study. The .pypsa-app/ artifact-tools
    clause only applies while the study skill is active, so light-mode
    project guidance stays uncluttered.
    """
    deps = ctx.deps
    if deps.project is None:
        return ""
    root = _project_dir_path(deps.project)
    workflow = deps.project.workflow_url
    if workflow:
        checkout_clause = f"a checkout of {workflow}"
        empty_clause = (
            "If the directory is empty, its clone is still materializing in "
            "the background: tell the user so and end the turn. Do not call "
            "create_workspace here, it would only re-queue the same clone."
        )
    else:
        checkout_clause = "an unpinned project directory"
        empty_clause = (
            "If the directory is empty, call create_workspace to clone and "
            "pin a workflow into it."
        )
    if study_active(deps):
        pypsa_app_clause = (
            " .pypsa-app/ inside it is app state, not workflow content; "
            "report.md, tracker.yaml and bundle.yaml there are managed "
            "through the artifact tools, direct writes under .pypsa-app/ "
            "remain off limits."
        )
    else:
        pypsa_app_clause = ""
    project_context = (
        f"This session works in {root}, {checkout_clause}; tool paths "
        f"are relative to it.{pypsa_app_clause} {empty_clause}"
    )
    if deps.exec_config is None:
        return project_context
    return f"{project_context}\n\n{_EXEC_WORKFLOW_GUIDANCE}\n{FIGURE_GUIDE}"


agent.instructions(study_instructions)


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
            lines.append(
                "Armed monitors, already waking this session, never re-arm one:"
            )
            lines += [
                f"- {m.kind} {m.name}, id {m.subject_id}, monitor {m.id}, "
                f"armed {m.started_at}, deadline {m.deadline or 'none'}"
                for m in monitors.armed
            ]
        if monitors.notes:
            lines.append("Since your last turn:")
            lines += [f"- {note}" for note in monitors.notes]
    if deps.halt is not None:
        lines.append(
            f"Tools are off for the rest of this turn: {deps.halt}. "
            "Tell the user what is running and end your reply."
        )
    return "\n".join(lines)


@agent.instructions
def monitor_instructions(ctx: RunContext[TurnDeps]) -> str:
    """The consultant-side wiring for `monitor_notice`, see it for the wording."""
    return monitor_notice(ctx.deps)


def _project_dir_path(project: ProjectDirInfo) -> Path:
    """The project directory the session's exec tools operate in."""
    return Path(project.workdir)


async def _require_project_dir(deps: TurnDeps) -> tuple[ExecConfig, Path]:
    """The active project directory, or a retryable error the model can act on."""
    if deps.exec_config is None:  # pragma: no cover, tools hidden without exec config
        msg = "Code execution is disabled."
        raise ModelRetry(msg)
    if deps.project is None:  # pragma: no cover, tools hidden without a project
        msg = "This session has no project."
        raise ModelRetry(msg)
    root = _project_dir_path(deps.project)
    # Also keeps the write tools from planting a directory tree outside any
    # git checkout before create_workspace has materialized the workdir.
    if not root.is_dir():
        result = await workspace_not_ready(deps)
        raise ModelRetry(result["error"])
    return deps.exec_config, root


def _safe_path(root: Path, user_path: str) -> Path:
    """Resolve a model-supplied path inside the project dir, rejecting escapes."""
    if Path(user_path).is_absolute():
        msg = f"Path must be relative to the project directory, got {user_path!r}."
        raise ModelRetry(msg)
    resolved = (root / user_path).resolve()
    if not resolved.is_relative_to(root.resolve()):
        msg = f"Path {user_path!r} escapes the project directory."
        raise ModelRetry(msg)
    return resolved


def _check_scope(
    target: Path, root: Path, scope: tuple[str, ...], *, kind: Literal["read", "write"]
) -> None:
    """Reject `target` outside a subagent's scope. Empty scope is unrestricted.

    `target` is already resolved (by `_safe_path`); this is the one place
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
        )
    except ExecutorError as e:
        return {"error": e.detail}
    return _exec_result(result)


# Re-exported for this module's other call sites. Canonical helper lives in
# agent.deps beside headers().
_back_channel_error = back_channel_error


async def workspace_not_ready(deps: TurnDeps) -> dict[str, Any]:
    """The shared not-ready result, read live off GET /agent/workspace.

    `failed` names the last clone attempt's error and points back at
    create_workspace. `absent` with an armed clone-task monitor in
    `deps.monitors` halts the turn, the session resumes once that monitor
    fires. `absent` with no such monitor just points at create_workspace,
    nothing to wait on yet.
    """
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/workspace", headers=_headers(deps)
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not read the workspace status: {e}"}
    if not response.is_success:
        detail = _back_channel_error(response)
        return {"error": f"Could not read the workspace status: {detail}"}
    body = json_dict(response)
    status = body["status"]
    if status == "failed":
        return {
            "error": f"workspace clone failed: {body['error']}. "
            "Call create_workspace to retry."
        }
    if status == "ready":  # pragma: no cover, callers only reach this when not ready
        return {"error": _WORKSPACE_NOT_READY_DETAIL}
    armed = deps.monitors.armed if deps.monitors is not None else []
    task_monitor = next(
        (m for m in armed if m.kind == "task" and m.name == _WORKSPACE_CLONE_TASK_NAME),
        None,
    )
    if task_monitor is not None:
        halt_turn(deps, f"monitor {task_monitor.id} armed on task {task_monitor.name}")
        return {
            "error": (
                f"workspace not ready: monitor {task_monitor.id} on the clone "
                "task is armed, the session resumes when it lands"
            )
        }
    return {"error": "workspace not ready, call create_workspace first"}


async def create_workspace_impl(
    deps: TurnDeps, workflow: str | None = None, ref: str | None = None
) -> dict[str, Any]:
    """Clone and pin the project's workflow through the app, in the background."""
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/workspace",
            headers=_headers(deps),
            json={"workflow": workflow, "ref": ref},
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not create the workspace: {e}"}
    if response.is_success:
        body = json_dict(response)
        halt_turn(
            deps,
            f"monitor {body['monitor_id']} armed on task {_WORKSPACE_CLONE_TASK_NAME}",
        )
        return body
    # Only the workspace-exists 409 means a prior call materialized it. Other 409s
    # (e.g. a pin conflict) must surface as errors, so match its exact phrase.
    detail = _back_channel_error(response)
    if (
        response.status_code == HTTPStatus.CONFLICT
        and "already has a workspace" in detail
    ):
        return {"status": "ready"}
    return {"error": detail}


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
    detail = _back_channel_error(response)
    if (
        response.status_code == HTTPStatus.CONFLICT
        and detail == _WORKSPACE_NOT_READY_DETAIL
    ):
        return await workspace_not_ready(deps)
    return {"error": detail}


async def activate_skill_impl(deps: TurnDeps, skill: str) -> dict[str, Any]:
    """Turn on a skill for the rest of the session through the app."""
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/activate-skill",
            headers=_headers(deps),
            json={"skill": skill},
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not activate the skill: {e}"}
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
    detail = _back_channel_error(response)
    if (
        response.status_code == HTTPStatus.CONFLICT
        and detail == _WORKSPACE_NOT_READY_DETAIL
    ):
        return await workspace_not_ready(deps)
    return {"error": detail}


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
    """Run a Python script from a temp file inside the project dir."""
    exec_config, root = await _require_project_dir(deps)
    tmp = tempfile.NamedTemporaryFile(  # noqa: SIM115 deleted in the finally below
        dir=root, suffix=".py", delete=False, mode="w", encoding="utf-8"
    )
    try:
        with tmp:
            tmp.write(script)
        return await _run_exec(deps, exec_config, [exec_config.python, tmp.name], root)
    finally:
        Path(tmp.name).unlink(missing_ok=True)  # noqa: ASYNC240 cheap local-FS call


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
        with target.open("rb") as handle:
            data = handle.read(cap + 1)
    except OSError as e:
        msg = f"Could not read {path!r}: {e}"
        raise ModelRetry(msg) from e
    if len(data) > cap:
        return data[:cap].decode(errors="replace") + "...[truncated]"
    return data.decode(errors="replace")


async def write_file_impl(
    deps: TurnDeps, path: str, content: str, *, scope: tuple[str, ...] = ()
) -> dict[str, Any]:
    """Write a project-dir file, creating parent directories inside it.

    `scope` restricts the path to a set of prefixes (a subagent grant).
    Empty means unrestricted.
    """
    _, root = await _require_project_dir(deps)
    target = _safe_path(root, path)
    _check_scope(target, root, scope, kind="write")
    target.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode()
    target.write_bytes(data)
    return {"path": path, "bytes_written": len(data)}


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
    target = _safe_path(root, path)
    _check_scope(target, root, scope, kind="write")
    try:
        content = target.read_text()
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
    target.write_bytes(content.replace(old_string, new_string).encode())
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


async def attach_figure_impl(
    deps: TurnDeps,
    path: str,
    name: str,
    caption: str = "",
    figure_id: str | None = None,
) -> dict[str, Any]:
    """Post a project-dir figure file to the back-channel, returning its reference."""
    _, root = await _require_project_dir(deps)
    target = _safe_path(root, path)
    try:
        data = target.read_bytes()
    except OSError as e:
        msg = f"Could not read {path!r}: {e}"
        raise ModelRetry(msg) from e
    form_data = {"name": name, "caption": caption}
    if figure_id is not None:
        form_data["figure_id"] = figure_id
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/figures",
            headers=_headers(deps),
            data=form_data,
            files={"file": (Path(path).name, data)},
        )
    except httpx.HTTPError as e:
        msg = f"Could not attach the figure: {e}"
        raise ModelRetry(msg) from e
    if not response.is_success:
        # A 422 here carries one rejection finding per line (JSON path plus
        # fix), the figure.json validator's output verbatim.
        raise ModelRetry(_back_channel_error(response))
    return json_dict(response)


@core_toolset.tool
async def save_report(
    ctx: RunContext[TurnDeps], name: str, markdown: str
) -> dict[str, Any]:
    """Save a markdown report into the app. Returns the created report reference."""
    response = await ctx.deps.http.post(
        f"{ctx.deps.app_base_url}/api/v1/agent/reports",
        headers=_headers(ctx.deps),
        json={"name": name, "markdown": markdown},
    )
    response.raise_for_status()
    return json_dict(response)


@core_toolset.tool
async def activate_skill(ctx: RunContext[TurnDeps], skill: str) -> dict[str, Any]:
    """Turn on a guided skill (e.g. "study") for the rest of the session.

    Call this ONLY after the user has confirmed they want the guided study,
    never on your own initiative from a suggestion you made in prose. It
    takes effect starting the next turn.
    """
    return await activate_skill_impl(ctx.deps, skill)


@core_toolset.tool(prepare=_project_present)
async def create_workspace(
    ctx: RunContext[TurnDeps], workflow: str | None = None, ref: str | None = None
) -> dict[str, Any]:
    """Clone the project's workflow into the project directory to work on.

    Omit workflow to use the project's pinned one, or the app's default
    workflow when the project has no pin yet. Returns {"status": "pending"}
    while the clone runs in the background, or {"status": "ready"} when the
    workspace already exists. Call this before reading or editing files when the
    checkout is not there yet.
    """
    return await create_workspace_impl(ctx.deps, workflow, ref)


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
    """Fetch the status of a dispatched run by its id."""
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


@core_toolset.tool(prepare=_exec_enabled, retries=2)
async def attach_figure(
    ctx: RunContext[TurnDeps],
    path: str,
    name: str,
    caption: str = "",
    figure_id: str | None = None,
) -> dict[str, Any]:
    """Attach a figure file from the project dir to the chat.

    A `.json` file is a chart following the figure.json contract (see the
    figure guide in your instructions); `.png`, `.svg` and `.html` files are
    shown as static files. The path is relative to the project directory.
    Pass `figure_id` from a prior attach to update that chart in place
    instead of creating a new one, the edit path for a revised chart. A
    rejected chart lists every finding with its JSON path and the fix;
    correct them and retry. Returns the created figure's reference, which is
    shown inline in the conversation.
    """
    return await attach_figure_impl(ctx.deps, path, name, caption, figure_id)
