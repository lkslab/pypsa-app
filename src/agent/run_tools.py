"""The consultant's two post-oracle dispatches: diagnose a run, analyse results.

Each runs a nested agent (`diagnostician`, `results_analyst`) and hands the
outer model the typed outcome as a dict. Both show only once a bundle run
has settled, the stage they exist for; the diagnostician additionally needs
the exec config its inspection tools run under.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent.deps import TurnDeps
from agent.diagnostician import run_diagnostician
from agent.results_analyst import run_results_analyst

run_toolset: FunctionToolset[TurnDeps] = FunctionToolset()

_NO_MODEL = "No model is configured for this turn."


def _post_oracle(deps: TurnDeps) -> bool:
    return deps.project is not None and deps.project.stage == "post-oracle"


async def _analyse_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the results analysis until a bundle run has settled."""
    return tool_def if _post_oracle(ctx.deps) else None


async def _diagnose_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the diagnosis until post-oracle, and without an exec config."""
    deps = ctx.deps
    return tool_def if _post_oracle(deps) and deps.exec_config is not None else None


@run_toolset.tool(prepare=_diagnose_enabled)
async def diagnose_run(ctx: RunContext[TurnDeps], run_id: str) -> dict[str, Any]:
    """Diagnose a failed run and prepare a dry-run-validated config fix.

    A nested diagnostician reads the run's log tail, inspects the checkout,
    applies the smallest config change a cited carrier card supports and dry-runs
    it. Returns cause, evidence, the fix (file, key, old_value, new_value,
    why) or null when the cause is not a config matter, dry_run_ok, and a
    plain_summary to present. Nothing is dispatched: present the fix, and
    once the user confirms record it as a bundle change and submit.

    Args:
        run_id: The failed run's id from the resume message.
    """
    if ctx.deps.model is None:
        return {"error": _NO_MODEL}
    outcome = await run_diagnostician(
        ctx.deps, run_id=run_id, usage=ctx.usage, parent_id=ctx.tool_call_id
    )
    return outcome.model_dump()


@run_toolset.tool(prepare=_analyse_enabled)
async def analyse_results(
    ctx: RunContext[TurnDeps],
    run_id: str,
    primary: str | None = None,
    request: str | None = None,
) -> dict[str, Any]:
    """Chart a settled scenario set's results and read its headline numbers.

    A nested analyst reads each scenario's solved network from the one run
    that carried the set, computes the numbers with pypsa and attaches the
    four results charts (the result chart, which is the scenario comparison
    across the set when there is more than one scenario, the optimised
    fleet, the energy flows, the dispatch), each under its anchor name.
    Returns the figures, each with its id, caption, headline and gist ready
    for `add_finding`, headline_numbers, gaps, and a plain_summary. The
    charts show in the chat as they attach; tell the user the headline
    numbers plainly, scenario against scenario, and file each figure in
    Findings in the same turn.

    Args:
        run_id: The settled submission's run id, from the resume message.
        primary: The scenario the question is about when it is not the
            reference, by name; the single-scenario charts read it.
            Defaults to the reference, the first of the set.
        request: A chart the user asked for after the series, in words;
            the analyst draws that one instead of the four.
    """
    if ctx.deps.model is None:
        return {"error": _NO_MODEL}
    outcome = await run_results_analyst(
        ctx.deps,
        run_id=run_id,
        primary=primary,
        request=request,
        usage=ctx.usage,
        parent_id=ctx.tool_call_id,
    )
    return outcome.model_dump()
