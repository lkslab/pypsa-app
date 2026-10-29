"""The exec family: code and file tools in the project directory, plus `snakemake`.

The `_impl` functions are the bodies the diagnostician subagent narrows.
"""

import re
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError, CallRefusal
from pypsa_app.backend.agent.deps import Exec, TurnDeps
from pypsa_app.backend.agent.runs_tools import dispatch_run
from pypsa_app.backend.errors import ErrorCode
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.projects.workdir import (
    read_workdir_file,
    write_workdir_file,
)
from pypsa_app.backend.utils.uploads import max_upload_bytes
from runner.calls.call import Call, ExecResult, JobClass, collect
from runner.errors import ExecutorError
from runner.snakemake_args import SnakemakeArgsError, parse_client_args, render

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="exec")


def available(deps: TurnDeps) -> bool:
    """The exec tools show only on a turn with code execution."""
    return deps.exec is not None


instructions = family.instructions(toolset, available)


async def _require_project_dir(deps: TurnDeps) -> tuple[Exec, Path]:
    """The exec surface and project directory, or a retryable error for the model."""
    if deps.exec is None:  # pragma: no cover, the family is hidden without exec
        msg = "Code execution is disabled."
        raise ModelRetry(msg)
    root = Path(deps.project.workdir)
    # Keeps the write tools from creating the workdir before clone_workflow does.
    if not root.is_dir():  # noqa: ASYNC240 one stat, no I/O worth a thread
        result = await calls.workflow_not_ready(deps)
        raise ModelRetry(result["error"])
    return deps.exec, root


async def _live_run(deps: TurnDeps) -> str | None:
    """The project's live run id, or None when idle, `CallError` on a failed lookup."""
    live = await calls.call(
        deps,
        lambda db, _access: turn_actions.session_live_run(
            db, calls.session_of(db, deps)
        ),
        action="live_run",
        write=False,
    )
    return None if live.run_id is None else str(live.run_id)


async def _live_run_or_error(deps: TurnDeps) -> str | dict[str, Any] | None:
    """`_live_run`, or the `{"error": ...}` tool result when the lookup fails."""
    try:
        return await _live_run(deps)
    except CallError as e:
        return await calls.error_result(deps, e)


def _exec_result(result: ExecResult) -> dict[str, Any]:
    return result.model_dump()


async def _run_exec(
    deps: TurnDeps,
    surface: Exec,
    argv: list[str],
    root: Path,
    *,
    timeout: int | None = None,  # noqa: ASYNC109 asyncio, not trio/anyio
    job: JobClass = "tool",
    stdin: str | None = None,
) -> dict[str, Any]:
    """Run one exec-tool command, reporting an `ExecutorError` as `{"error": ...}`.

    `timeout` defaults to the tool-call timeout.
    """
    # Mode is fixed at queue time, a run dispatched during the wait does not flip it.
    live = await _live_run_or_error(deps)
    if isinstance(live, dict):
        return live
    policy = deps.project.policy(workdir_readonly=live is not None)
    try:
        result = await collect(
            surface.executor,
            Call(
                argv=argv,
                cwd=root,
                timeout=timeout if timeout is not None else surface.config.timeout,
                output_cap=surface.config.output_cap,
                job=job,
                stdin=stdin,
                policy=policy,
            ),
        )
    except ExecutorError as e:
        return {"error": e.detail}
    return _exec_result(result)


async def snakemake_impl(
    deps: TurnDeps,
    targets: list[str] | None = None,
    configfile: str | None = None,
    extra_args: list[str] | None = None,
    *,
    execute: bool = False,
    backend: str | None = None,
) -> dict[str, Any]:
    """Dry-run snakemake locally, or dispatch a real run through the app.

    A dry run ignores ``backend``. ``extra_args`` is validated on both paths but
    only a dry run renders it.
    """
    try:
        parsed = parse_client_args(extra_args)
    except SnakemakeArgsError as e:
        return {"error": str(e)}
    if not execute:
        surface, root = await _require_project_dir(deps)
        # -n is prepended so a dry-run call can never become a real run. Targets
        # join the positionals in one "--" group, clear of any preceding nargs flag.
        parsed = replace(parsed, positionals=(*parsed.positionals, *(targets or ())))
        try:
            ref = await surface.envs.ensure_env(str(root))
        except ExecutorError as e:
            return {"error": e.detail}
        argv = [
            surface.executor.pixi,
            "run",
            "--manifest-path",
            ref.manifest_path,
            "--no-install",
            "snakemake",
            "-n",
            *(["--configfile", configfile] if configfile else []),
            *render(parsed),
        ]
        return await _run_exec(
            deps,
            surface,
            argv,
            root,
            timeout=surface.config.dryrun_timeout,
            job="dryrun",
        )
    return await dispatch_run(
        deps,
        configfile=configfile,
        targets=targets,
        extra_args=extra_args,
        backend=backend,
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
    surface, root = await _require_project_dir(deps)
    if _is_foreground_snakemake(command):
        return {
            "error": "Refusing to run a full snakemake workflow in the shell. Use the "
            "snakemake tool (execute=True to dispatch, or execute=False for a dry-run)."
        }
    return await _run_exec(deps, surface, ["/bin/sh", "-c", command], root)


async def _read(deps: TurnDeps, path: str, limit: int) -> bytes:
    """A visible project file's first `limit` bytes, a refusal as a `ModelRetry`."""
    try:
        return await calls.call(
            deps,
            lambda _db, access: read_workdir_file(access.project, path, limit),
            action="read_file",
            write=False,
        )
    except CallRefusal as e:
        raise ModelRetry(e.detail) from e
    except CallError as e:
        msg = f"Could not read {path!r}: {e}"
        raise ModelRetry(msg) from e


async def _write(deps: TurnDeps, path: str, content: str, action: str) -> str | None:
    """Write through the workdir service: None on success, else the live-run error.

    Any other refusal is a `ModelRetry`, so the model picks a different path.
    """
    try:
        await calls.call(
            deps,
            lambda db, access: write_workdir_file(db, access, path, content),
            action=action,
        )
    except CallRefusal as e:
        if e.code == ErrorCode.WORKFLOW_NOT_READY:
            raise ModelRetry((await calls.workflow_not_ready(deps))["error"]) from e
        run_id = e.body.get("run_id")
        if run_id is None:
            raise ModelRetry(e.detail) from e
        return (
            f"{e.detail}. Call cancel_run({run_id}) if this session dispatched it, "
            "otherwise ask the user to cancel it from the run page or wait."
        )
    return None


async def read_file_impl(deps: TurnDeps, path: str) -> str:
    """Read a project-dir file, capped at the configured output size."""
    surface, _ = await _require_project_dir(deps)
    cap = surface.config.output_cap
    # read one byte past the cap so a huge artifact never goes fully resident
    data = await _read(deps, path, cap + 1)
    if len(data) > cap:
        return data[:cap].decode(errors="replace") + "...[truncated]"
    return data.decode(errors="replace")


async def edit_file_impl(
    deps: TurnDeps, path: str, old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace the single occurrence of old_string in a project-dir file."""
    await _require_project_dir(deps)
    limit = max_upload_bytes()
    data = await _read(deps, path, limit + 1)
    if len(data) > limit:
        msg = f"{path} is too large to edit, use write_file or a script"
        raise ModelRetry(msg)
    try:
        content = data.decode()
    except UnicodeDecodeError as err:
        msg = f"{path} is not UTF-8 text, use write_file or a script"
        raise ModelRetry(msg) from err
    count = content.count(old_string)
    if count == 0:
        msg = f"old_string not found in {path}"
        raise ModelRetry(msg)
    if count > 1:
        msg = f"old_string is not unique in {path} ({count} matches), add more context"
        raise ModelRetry(msg)
    if error := await _write(
        deps, path, content.replace(old_string, new_string), "edit_file"
    ):
        return {"error": error}
    return {"path": path, "replacements": 1}


@effects.tool(toolset, touches=frozenset({"workdir", "networks"}))
async def run_python(ctx: RunContext[TurnDeps], script: str) -> dict[str, Any]:
    """Run a Python script in the project dir. Returns stdout, stderr and exit code."""
    surface, root = await _require_project_dir(ctx.deps)
    return await _run_exec(
        ctx.deps, surface, [surface.config.python, "-"], root, stdin=script
    )


@effects.tool(toolset, touches=frozenset({"workdir", "networks"}))
async def run_shell(ctx: RunContext[TurnDeps], command: str) -> dict[str, Any]:
    """Run a shell command in the project dir. Returns stdout, stderr and exit code."""
    return await run_shell_impl(ctx.deps, command)


@effects.tool(toolset, touches=frozenset({"runs", "session", "project-contents"}))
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


@effects.tool(toolset, touches=frozenset())
async def read_file(ctx: RunContext[TurnDeps], path: str) -> str:
    """Read a file from the project dir. The path is relative to its root."""
    return await read_file_impl(ctx.deps, path)


@effects.tool(toolset, touches=frozenset({"workdir"}))
async def write_file(
    ctx: RunContext[TurnDeps], path: str, content: str
) -> dict[str, Any]:
    """Write a file in the project dir. The path is relative to its root."""
    await _require_project_dir(ctx.deps)
    if error := await _write(ctx.deps, path, content, "write_file"):
        return {"error": error}
    return {"path": path, "bytes_written": len(content.encode())}


@effects.tool(toolset, touches=frozenset({"workdir"}))
async def edit_file(
    ctx: RunContext[TurnDeps], path: str, old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace one exact, unique occurrence of old_string in a project-dir file."""
    return await edit_file_impl(ctx.deps, path, old_string, new_string)
