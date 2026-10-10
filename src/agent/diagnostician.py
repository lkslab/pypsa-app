"""The diagnostician subagent: why a run failed, and a dry-run-checked config fix."""

from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from agent.context import TREE
from agent.exec_tools import (
    edit_file_impl,
    get_run_status_impl,
    read_file_impl,
    run_shell_impl,
    snakemake_impl,
)
from agent.subagents import SubagentDeps, SubagentSpec, define, register


class RunInput(BaseModel):
    """The one failed run to diagnose."""

    run_id: str


class Fix(BaseModel):
    """A config change the diagnostician applied."""

    file: str
    key: str
    old_value: str = ""
    new_value: str
    why: str


class Diagnosis(BaseModel):
    """What went wrong with a run and, when it is a config matter, the fix."""

    run_id: str
    cause: str
    evidence: list[str] = Field(default_factory=list)
    fix: Fix | None = None
    dry_run_ok: bool = False
    dry_run_tail: str = ""
    plain_summary: str


diagnostician_toolset: FunctionToolset[SubagentDeps[RunInput]] = FunctionToolset()


@diagnostician_toolset.tool
async def get_run_status(ctx: RunContext[SubagentDeps[RunInput]]) -> dict[str, Any]:
    """The failed run's status, error and failed jobs with their tracebacks."""
    return await get_run_status_impl(ctx.deps.turn, ctx.deps.input.run_id, passive=True)


@diagnostician_toolset.tool
async def read_file(ctx: RunContext[SubagentDeps[RunInput]], path: str) -> str:
    """Read a project-dir file."""
    return await read_file_impl(ctx.deps.turn, path)


@diagnostician_toolset.tool
async def run_shell(
    ctx: RunContext[SubagentDeps[RunInput]], command: str
) -> dict[str, Any]:
    """Run a shell command in the project dir (git status, git diff, grep)."""
    return await run_shell_impl(ctx.deps.turn, command)


@diagnostician_toolset.tool
async def edit_file(
    ctx: RunContext[SubagentDeps[RunInput]],
    path: str,
    old_string: str,
    new_string: str,
) -> dict[str, Any]:
    """Replace the single occurrence of old_string in a project-dir file."""
    return await edit_file_impl(ctx.deps.turn, path, old_string, new_string)


@diagnostician_toolset.tool
async def dry_run(
    ctx: RunContext[SubagentDeps[RunInput]],
    targets: list[str] | None = None,
    configfile: str | None = None,
    extra_args: list[str] | None = None,
) -> dict[str, Any]:
    """Dry-run snakemake in the project dir to validate a config change.

    extra_args are extra snakemake CLI args. Repeated --set-resources,
    --set-threads, --set-scatter, --set-resource-scopes and --config merge
    per key, the last value per key wins. Destructive or state-faking flags
    (--unlock, --delete-*-output, --cleanup-*, --touch, --dry-run/-n,
    --directory) are refused everywhere. --profile, --workflow-profile,
    --executor, --configfile and --logger are set by the app and refused
    too; pass a config file through configfile.
    """
    return await snakemake_impl(
        ctx.deps.turn, targets, configfile, extra_args, execute=False
    )


DIAGNOSTICIAN: SubagentSpec[RunInput, Diagnosis] = define(
    TREE,
    "diagnostician",
    input_type=RunInput,
    output_type=Diagnosis,
    toolsets=[diagnostician_toolset],
)
register(DIAGNOSTICIAN)
