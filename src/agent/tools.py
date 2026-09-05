"""The assistant agent and its tools.

Most tools call the pypsa-app API. The exec tools additionally run commands
through the executor seam inside the session's project directory, and are hidden
unless the turn carries both an exec config and a project.
"""

import logging
import re
import tempfile
from http import HTTPStatus
from pathlib import Path, PurePosixPath
from typing import Any

import httpx
from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.tools import ToolDefinition

from agent.artifact_tools import artifact_toolset
from agent.baseline_tools import baseline_toolset
from agent.bundle_tools import bundle_toolset
from agent.check_tools import check_toolset
from agent.deps import TurnDeps, back_channel_error
from agent.deps import headers as _headers
from agent.executor import ExecResult
from agent.knowledge_tools import knowledge_toolset
from agent.plot_tools import plot_toolset
from agent.policy_tools import policy_toolset
from agent.schemas import ExecConfig, ProjectDirInfo

logger = logging.getLogger(__name__)

INSTRUCTIONS = """\
You are the PyPSA App assistant. You help users understand their energy system
networks and write reports about them.

You can list the user's networks and save markdown reports into the app.
Reports use `## ` headings for sections. Do not include a `# ` title line,
the report name is passed separately. When the user asks for a report or a
written summary, save it with save_report and tell them where to find it.
Keep chat answers concise.

Workflows run only through the snakemake tool. Never run snakemake in the shell,
it is rejected there and would time out anyway. Call snakemake with execute=False
first to dry-run-validate in the project, then execute=True to dispatch. A
dispatched run finishes later. The turn ends after dispatch and the conversation
resumes automatically when the run completes, so do not wait or poll in a loop.
After a failed run, diagnose it, then prepare and dry-run-validate a fix. Wait for
the user's confirmation before re-dispatching. Never auto-redispatch a fix.
Once a run has solved a network, promote its output file (.nc, .h5 or .xlsx)
with promote_network to turn it into a saved network in the app.
A figure (.png, .svg or .html) written into the project directory is shown in
the chat when you call attach_figure on it.

You answer questions about PyPSA energy models from a curated knowledge base,
never from memory. pypsa-eur is the default model; use pypsa-earth for
geographies outside Europe. Retrieval discipline:
1. Before promising anything, read the country's data-quality grades with
   get_data_quality and the topic's verdict with get_topic_card. Say the
   coverage verdict (ready, partial, gap) and the gap assessment to the user
   before any "yes we can model that".
2. A topic card without schema_version 2 cannot scope a study. Say so and stop.
   A method whose status is draft does not exist for promises.
3. Open one card at a time: list_topics, then one get_topic_card, then only
   the recipes and methods that card names. Never enumerate the whole base.
4. Every factual claim about the model names the card, recipe or method it
   came from, with its version anchor when you quote a mechanism.
5. If the knowledge base has no card for the question, say that plainly and
   name the nearest topic instead of improvising.
"""


agent: Agent[TurnDeps, str] = Agent(
    deps_type=TurnDeps,
    instructions=INSTRUCTIONS,
    toolsets=[
        knowledge_toolset,
        policy_toolset,
        artifact_toolset,
        baseline_toolset,
        plot_toolset,
        bundle_toolset,
        check_toolset,
    ],
)


@agent.tool
async def list_networks(ctx: RunContext[TurnDeps]) -> list[dict[str, Any]]:
    """List the user's energy system networks with their ids and names."""
    response = await ctx.deps.http.get(
        f"{ctx.deps.app_base_url}/api/v1/agent/networks", headers=_headers(ctx.deps)
    )
    response.raise_for_status()
    return response.json()


async def _exec_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the exec tools unless the turn has an exec config and a project."""
    deps = ctx.deps
    active = deps.exec_config is not None and deps.project is not None
    return tool_def if active else None


@agent.instructions
def project_instructions(ctx: RunContext[TurnDeps]) -> str:
    """Tell the model about the session's project working tree."""
    deps = ctx.deps
    if deps.exec_config is None or deps.project is None:
        return ""
    root = _project_dir_path(deps.exec_config, deps.project)
    workflow = deps.project.workflow_url or "the project workflow"
    return (
        f"This session works in {root}, a checkout of {workflow}; tool paths "
        "are relative to it. .pypsa-app/ inside it is app state, not workflow "
        "content; report.md, tracker.yaml and bundle.yaml there are managed "
        "through the artifact tools, direct writes under .pypsa-app/ remain "
        "off limits. If the directory "
        "is empty, call create_workspace, tell the user the clone is "
        "materializing in the background, and end the turn. Otherwise edit the "
        "config, dispatch with the snakemake tool, read outputs in place, and "
        "promote a solved network with promote_network. Check `git status` and "
        "`git diff` first; the tree may carry edits from earlier turns."
    )


@agent.instructions
def artifact_instructions(ctx: RunContext[TurnDeps]) -> str:
    """Tell the model about the session's tracked artifacts and their discipline."""
    if ctx.deps.project is None:
        return ""
    return (
        "report.md, tracker.yaml and bundle.yaml are the session's tracked "
        "artifacts; read, write and edit them only through the artifact tools "
        "(read_artifact, write_artifact, edit_artifact), never by writing into "
        ".pypsa-app/ directly. Each write or edit returns a verdict of "
        "pass/warn/fail/skip findings; any finding at level fail ([FAIL]) must "
        "be fixed before moving on, warn findings are advisory."
    )


@agent.instructions
def bundle_instructions(ctx: RunContext[TurnDeps]) -> str:
    """Tell the model when and how a bundle executes as a run."""
    if ctx.deps.project is None:
        return ""
    return (
        "A bundle executes only through submit_bundle, and only once report.md, "
        "tracker.yaml and bundle.yaml all pass their checks. In this deployment "
        "only config changes execute: a bundle declaring any other change kind "
        "is refused at submit. When the run's verdict arrives on resume, record "
        "it in the tracker's runs key and the iteration's run record before "
        "interpreting the results."
    )


@agent.instructions
def baseline_instructions(ctx: RunContext[TurnDeps]) -> str:
    """Tell the model when and how to use the session's baseline run."""
    if ctx.deps.project is None:
        return ""
    return (
        "The baseline is the status quo every figure in this study compares "
        "against: one solved run per model and config variant. Call "
        "ensure_baseline once per study, before the validation figures, and "
        "reuse its result rather than calling it again. A baseline that is "
        "not ready yet is still running; report that to the user as running "
        "and end the turn, the session resumes automatically once it "
        "settles. Never poll it in a loop."
    )


@agent.instructions
def figure_instructions(ctx: RunContext[TurnDeps]) -> str:
    """Tell the model how figures reach the report, when a project is active."""
    if ctx.deps.project is None:
        return ""
    return (
        "Figures come only from the plot tool, one per call. The four "
        "Validation figures are assumptions, network_map with layer fleet, "
        "network_map with layer grid, and demand_validation, all on the "
        "baseline. Embed a figure in report.md as "
        "`![<what it shows>](figures/<figure_id>)` followed by one italic "
        "caption line, using the exact figure_id the tool returned. Never "
        "reuse a figure index across figures."
    )


@agent.instructions
def session_instructions(ctx: RunContext[TurnDeps]) -> str:
    """Extra instructions the user set for this session."""
    return ctx.deps.instructions or ""


def _project_dir_path(exec_config: ExecConfig, project: ProjectDirInfo) -> Path:
    """The project directory the session's exec tools operate in."""
    return Path(exec_config.projects_root) / project.project_id


def _require_project_dir(deps: TurnDeps) -> tuple[ExecConfig, Path]:
    """The active project directory, or a retryable error the model can act on."""
    if deps.exec_config is None:  # pragma: no cover, tools hidden without exec config
        msg = "Code execution is disabled."
        raise ModelRetry(msg)
    if deps.project is None:  # pragma: no cover, tools hidden without a project
        msg = "This session has no project."
        raise ModelRetry(msg)
    return deps.exec_config, _project_dir_path(deps.exec_config, deps.project)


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


def _exec_result(result: ExecResult) -> dict[str, Any]:
    return result.model_dump()


# Re-exported for this module's other call sites. Canonical helper lives in
# agent.deps beside headers(), shared with plotter.py.
_back_channel_error = back_channel_error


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
        return response.json()
    # Only the workspace-exists 409 means a prior call materialized it. Other 409s
    # (e.g. a pin conflict) must surface as errors, so match its exact phrase.
    detail = _back_channel_error(response)
    if (
        response.status_code == HTTPStatus.CONFLICT
        and "already has a workspace" in detail
    ):
        return {"status": "ready"}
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
        exec_config, root = _require_project_dir(deps)
        # -n is owned by the tool and prepended, so a bare no-dry-run call is impossible
        argv = (
            ["snakemake", "-n"]
            + (["--configfile", configfile] if configfile else [])
            + (extra_args or [])
            + (targets or [])
        )
        result = await deps.executor.run(
            argv, root, exec_config.timeout, exec_config.output_cap
        )
        return _exec_result(result)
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
        return response.json()
    return {"error": _back_channel_error(response)}


async def get_run_status_impl(deps: TurnDeps, run_id: str) -> dict[str, Any]:
    """Fetch a dispatched run's status through the app."""
    try:
        response = await deps.http.get(
            f"{deps.app_base_url}/api/v1/agent/runs/{run_id}",
            headers=_headers(deps),
        )
    except httpx.HTTPError as e:
        return {"error": f"Could not fetch run status: {e}"}
    if response.is_success:
        return response.json()
    return {"error": _back_channel_error(response)}


async def run_python_impl(deps: TurnDeps, script: str) -> dict[str, Any]:
    """Run a Python script from a temp file inside the project dir."""
    exec_config, root = _require_project_dir(deps)
    tmp = tempfile.NamedTemporaryFile(  # noqa: SIM115 deleted in the finally below
        dir=root, suffix=".py", delete=False, mode="w", encoding="utf-8"
    )
    try:
        with tmp:
            tmp.write(script)
        result = await deps.executor.run(
            [exec_config.python, tmp.name],
            root,
            exec_config.timeout,
            exec_config.output_cap,
        )
    finally:
        Path(tmp.name).unlink(missing_ok=True)  # noqa: ASYNC240 cheap local-FS call
    return _exec_result(result)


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
    exec_config, root = _require_project_dir(deps)
    if _is_foreground_snakemake(command):
        return {
            "error": "Refusing to run a full snakemake workflow in the shell. Use the "
            "snakemake tool (execute=True to dispatch, or execute=False for a dry-run)."
        }
    result = await deps.executor.run(
        ["/bin/sh", "-c", command], root, exec_config.timeout, exec_config.output_cap
    )
    return _exec_result(result)


async def read_file_impl(deps: TurnDeps, path: str) -> str:
    """Read a project-dir file, capped at the configured output size."""
    exec_config, root = _require_project_dir(deps)
    target = _safe_path(root, path)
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


async def write_file_impl(deps: TurnDeps, path: str, content: str) -> dict[str, Any]:
    """Write a project-dir file, creating parent directories inside it."""
    _, root = _require_project_dir(deps)
    target = _safe_path(root, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode()
    target.write_bytes(data)
    return {"path": path, "bytes_written": len(data)}


async def edit_file_impl(
    deps: TurnDeps, path: str, old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace the single occurrence of old_string in a project-dir file."""
    _, root = _require_project_dir(deps)
    target = _safe_path(root, path)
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
        return response.json()
    return {"error": _back_channel_error(response)}


async def attach_figure_impl(
    deps: TurnDeps, path: str, name: str, caption: str = ""
) -> dict[str, Any]:
    """Post a project-dir figure file to the back-channel, returning its reference."""
    _, root = _require_project_dir(deps)
    target = _safe_path(root, path)
    try:
        data = target.read_bytes()
    except OSError as e:
        msg = f"Could not read {path!r}: {e}"
        raise ModelRetry(msg) from e
    try:
        response = await deps.http.post(
            f"{deps.app_base_url}/api/v1/agent/figures",
            headers=_headers(deps),
            data={"name": name, "caption": caption},
            files={"file": (Path(path).name, data)},
        )
    except httpx.HTTPError as e:
        msg = f"Could not attach the figure: {e}"
        raise ModelRetry(msg) from e
    if not response.is_success:
        raise ModelRetry(_back_channel_error(response))
    return response.json()


@agent.tool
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
    return response.json()


@agent.tool(prepare=_exec_enabled)
async def create_workspace(
    ctx: RunContext[TurnDeps], workflow: str | None = None, ref: str | None = None
) -> dict[str, Any]:
    """Clone the project's workflow into the project directory to work on.

    Omit workflow to use the project's pinned one. Returns {"status": "pending"}
    while the clone runs in the background, or {"status": "ready"} when the
    workspace already exists. Call this before reading or editing files when the
    checkout is not there yet.
    """
    return await create_workspace_impl(ctx.deps, workflow, ref)


@agent.tool(prepare=_exec_enabled)
async def promote_network(
    ctx: RunContext[TurnDeps], path: str, run_id: str | None = None
) -> dict[str, Any]:
    """Promote a produced network file (.nc, .h5 or .xlsx) into a saved network.

    The path is relative to the project directory. Pass run_id to record the run
    that produced it. Returns the created network's id and name.
    """
    return await promote_network_impl(ctx.deps, path, run_id)


@agent.tool(prepare=_exec_enabled)
async def run_python(ctx: RunContext[TurnDeps], script: str) -> dict[str, Any]:
    """Run a Python script in the project dir. Returns stdout, stderr and exit code."""
    return await run_python_impl(ctx.deps, script)


@agent.tool(prepare=_exec_enabled)
async def run_shell(ctx: RunContext[TurnDeps], command: str) -> dict[str, Any]:
    """Run a shell command in the project dir. Returns stdout, stderr and exit code."""
    return await run_shell_impl(ctx.deps, command)


@agent.tool(prepare=_exec_enabled)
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


@agent.tool(prepare=_exec_enabled)
async def get_run_status(ctx: RunContext[TurnDeps], run_id: str) -> dict[str, Any]:
    """Fetch the status of a dispatched run by its id."""
    return await get_run_status_impl(ctx.deps, run_id)


@agent.tool(prepare=_exec_enabled)
async def read_file(ctx: RunContext[TurnDeps], path: str) -> str:
    """Read a file from the project dir. The path is relative to its root."""
    return await read_file_impl(ctx.deps, path)


@agent.tool(prepare=_exec_enabled)
async def write_file(
    ctx: RunContext[TurnDeps], path: str, content: str
) -> dict[str, Any]:
    """Write a file in the project dir. The path is relative to its root."""
    return await write_file_impl(ctx.deps, path, content)


@agent.tool(prepare=_exec_enabled)
async def edit_file(
    ctx: RunContext[TurnDeps], path: str, old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace one exact, unique occurrence of old_string in a project-dir file."""
    return await edit_file_impl(ctx.deps, path, old_string, new_string)


@agent.tool(prepare=_exec_enabled)
async def attach_figure(
    ctx: RunContext[TurnDeps], path: str, name: str, caption: str = ""
) -> dict[str, Any]:
    """Attach a figure file (.png, .svg or .html) from the project dir to the chat.

    The path is relative to the project directory. Returns the created
    figure's reference, which is shown inline in the conversation.
    """
    return await attach_figure_impl(ctx.deps, path, name, caption)
