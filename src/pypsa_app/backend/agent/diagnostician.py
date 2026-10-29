"""The diagnostician subagent: why a run failed, and a dry-run-checked config fix."""

from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.exec_tools import (
    edit_file_impl,
    get_run_status_impl,
    read_file_impl,
    run_shell_impl,
    snakemake_impl,
)
from pypsa_app.backend.agent.subagents import (
    SubagentDeps,
    SubagentSpec,
    define,
    register,
)
from pypsa_app.backend.schemas.study import RunJobCauseClass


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
    cause_class: RunJobCauseClass | None = None
    evidence: list[str] = Field(default_factory=list)
    fix: Fix | None = None
    dry_run_ok: bool = False
    dry_run_tail: str = ""
    plain_summary: str
    outcome: Literal["diagnosed"] = "diagnosed"


class NotDiagnosable(BaseModel):
    """The run cannot be diagnosed: it has not finished, or it does not exist."""

    outcome: Literal["not_diagnosable"]
    run_id: str
    status: str = ""
    reason: str


diagnostician_toolset: FunctionToolset[SubagentDeps] = FunctionToolset()


@effects.tool(diagnostician_toolset, touches=frozenset())
async def get_run_status(ctx: RunContext[SubagentDeps], run_id: str) -> dict[str, Any]:
    """A run's status, error and failed jobs with their tracebacks."""
    return await get_run_status_impl(ctx.deps.turn, run_id, passive=True)


@effects.tool(diagnostician_toolset, touches=frozenset())
async def read_file(ctx: RunContext[SubagentDeps], path: str) -> str:
    """Read a project-dir file."""
    return await read_file_impl(ctx.deps.turn, path)


@effects.tool(diagnostician_toolset, touches=frozenset({"workdir", "networks"}))
async def run_shell(ctx: RunContext[SubagentDeps], command: str) -> dict[str, Any]:
    """Run a shell command in the project dir (git status, git diff, grep)."""
    return await run_shell_impl(ctx.deps.turn, command)


@effects.tool(diagnostician_toolset, touches=frozenset({"workdir"}))
async def edit_file(
    ctx: RunContext[SubagentDeps],
    path: str,
    old_string: str,
    new_string: str,
) -> dict[str, Any]:
    """Replace the single occurrence of old_string in a project-dir file."""
    return await edit_file_impl(ctx.deps.turn, path, old_string, new_string)


@effects.tool(diagnostician_toolset, touches=frozenset())
async def dry_run(
    ctx: RunContext[SubagentDeps],
    targets: list[str] | None = None,
    configfile: str | None = None,
    extra_args: list[str] | None = None,
) -> dict[str, Any]:
    """Dry-run snakemake in the project dir to validate a config change."""
    return await snakemake_impl(
        ctx.deps.turn, targets, configfile, extra_args, execute=False
    )


DIAGNOSTICIAN: SubagentSpec[Diagnosis | NotDiagnosable] = define(
    TREE,
    "diagnostician",
    output_type=[Diagnosis, NotDiagnosable],
    toolsets=[diagnostician_toolset],
)
register(DIAGNOSTICIAN)
