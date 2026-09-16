"""The diagnostician: a nested agent that works out why a run failed.

The consultant never opens the checkout to debug. It hands the failed run's
id to the diagnostician, which reads the run's status and log tail, inspects
the tree, proposes the smallest config change a cited card supports,
applies it and dry-run-validates it, and returns a typed diagnosis. The
user's confirmation and the resubmission stay with the consultant: the
diagnostician cannot dispatch, its snakemake is a dry run only.

Runs through `subagent.run_nested`: the outer turn's model and usage, every
inspection call forwarded to the outer stream tagged "diagnostician".
"""

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.usage import RunUsage

from agent.deps import TurnDeps
from agent.subagent import run_nested
from agent.workdir import (
    edit_file_impl,
    get_run_status_impl,
    read_file_impl,
    run_shell_impl,
    snakemake_impl,
)

DIAGNOSTICIAN_INSTRUCTIONS = """\
You diagnose one failed workflow run and return a typed diagnosis. You never
talk to the user, never write the session's artifacts, and never dispatch a
run; the consultant presents your diagnosis and asks the user before
anything is resubmitted.

Procedure:
1. Call get_run_status first: its log_tail holds the run's last lines,
   its failed_scenarios the scenario whose job broke (the run carries every
   scenario of the set; a `run=` wildcard in the log names it too). Find
   the failing rule and the error it raised; quote the lines that show it
   in evidence.
2. Inspect the checkout with read_file and run_shell (git status, git diff,
   grep) to see what the run used: the config the bundle wrote, the rule's
   inputs. Never touch .pypsa-app/, it is app state.
3. Propose the smallest config change that removes the cause and that a
   carrier or method card the study cites actually supports; a fix here is
   a config change, and a failure inside a file the submission stitched
   onto the checkout (a method's rule or script, listed by get_run_status
   under overlay_files) is reported in cause, never patched. Apply the
   config change with edit_file, then
   validate it with dry_run, passing the run's own configfile from
   get_run_status (the submission's base config; the scenarios file it
   names rides along) and, as targets, only the failed scenario's own
   paths from its scenarios entry, so the dry run sees that scenario's
   folded config, and report whether the dry run passed with its last
   lines.
   When the cause is not a config matter (a missing dependency, a broken
   input, a solver crash), leave fix empty and say so in cause.
4. plain_summary is two to four sentences for a lay reader: what broke,
   in words, and what the fix changes. cause names the rule and the error.
If the run cannot be read at all, return DiagnosisFailure.
"""

# Status, a handful of reads and shell calls, one edit, one dry run, the answer.
DIAGNOSIS_REQUEST_LIMIT = 16


class Fix(BaseModel):
    """One config change, as a bundle `config` change records it."""

    file: str
    key: str
    old_value: str = ""
    new_value: str
    why: str


class Diagnosis(BaseModel):
    """Why the run failed and what to change, for the consultant to present."""

    run_id: str
    cause: str
    evidence: list[str] = Field(default_factory=list)
    fix: Fix | None = None
    dry_run_ok: bool = False
    dry_run_tail: str = ""
    plain_summary: str


class DiagnosisFailure(BaseModel):
    """The run could not be read or diagnosed."""

    error: str


@dataclass
class DiagnosticianDeps:
    turn: TurnDeps
    run_id: str


diagnostician_agent: Agent[DiagnosticianDeps, Diagnosis | DiagnosisFailure] = Agent(
    deps_type=DiagnosticianDeps,
    output_type=(Diagnosis, DiagnosisFailure),
    instructions=DIAGNOSTICIAN_INSTRUCTIONS,
)


@diagnostician_agent.tool
async def get_run_status(ctx: RunContext[DiagnosticianDeps]) -> dict[str, Any]:
    """The failed run's status, exit code and log_tail. Call it first."""
    return await get_run_status_impl(ctx.deps.turn, ctx.deps.run_id)


@diagnostician_agent.tool
async def read_file(ctx: RunContext[DiagnosticianDeps], path: str) -> str:
    """Read a file from the checkout. The path is relative to its root."""
    return await read_file_impl(ctx.deps.turn, path)


@diagnostician_agent.tool
async def run_shell(ctx: RunContext[DiagnosticianDeps], command: str) -> dict[str, Any]:
    """Run an inspection command in the checkout (git status, git diff, grep).

    Returns stdout, stderr and exit code. A workflow run is refused here.
    """
    return await run_shell_impl(ctx.deps.turn, command)


@diagnostician_agent.tool
async def edit_file(
    ctx: RunContext[DiagnosticianDeps], path: str, old_string: str, new_string: str
) -> dict[str, Any]:
    """Replace one exact, unique occurrence of old_string in a checkout file."""
    return await edit_file_impl(ctx.deps.turn, path, old_string, new_string)


@diagnostician_agent.tool
async def dry_run(
    ctx: RunContext[DiagnosticianDeps],
    targets: list[str] | None = None,
    configfile: str | None = None,
    extra_args: list[str] | None = None,
) -> dict[str, Any]:
    """Dry-run the workflow (snakemake -n) to validate a fix. Never dispatches.

    Returns stdout, stderr and exit code.
    """
    return await snakemake_impl(
        ctx.deps.turn, targets, configfile, extra_args, execute=False
    )


async def run_diagnostician(
    deps: TurnDeps,
    *,
    run_id: str,
    usage: RunUsage,
    parent_id: str | None = None,
) -> Diagnosis | DiagnosisFailure:
    """Diagnose one failed run, returning the diagnosis or why none could be made."""
    return await run_nested(
        diagnostician_agent,
        f"Failed run: {run_id}",
        deps=deps,
        nested_deps=DiagnosticianDeps(turn=deps, run_id=run_id),
        usage=usage,
        name="diagnostician",
        parent_id=parent_id,
        on_failure=lambda message: DiagnosisFailure(error=message),
        request_limit=DIAGNOSIS_REQUEST_LIMIT,
    )
