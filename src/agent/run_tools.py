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
    question_is_delta: bool = True,  # noqa: FBT001, FBT002 pydantic-ai tool schema, exposed to the model
) -> dict[str, Any]:
    """Render a settled run's results series and read its headline numbers.

    A nested analyst renders the four Results figures on the run's network
    (the result figure, the energy flows, the optimised fleet map, the
    dispatch weeks), each citing the run. Returns figures with their report
    anchors, figure ids and captions, headline_numbers, draft_bullets for
    Results, gaps, and a plain_summary. Embed each figure at its anchor with
    its caption as the italic line, then write Results from the numbers.

    Args:
        run_id: The settled run's id from the resume message.
        question_is_delta: Whether the question asks what a change does,
            which makes the result figure a comparison against the baseline.
    """
    if ctx.deps.model is None:
        return {"error": _NO_MODEL}
    outcome = await run_results_analyst(
        ctx.deps,
        run_id=run_id,
        question_is_delta=question_is_delta,
        usage=ctx.usage,
        parent_id=ctx.tool_call_id,
    )
    return outcome.model_dump()
