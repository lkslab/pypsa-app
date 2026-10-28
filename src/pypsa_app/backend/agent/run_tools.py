"""The post-oracle results analysis, a nested `results_analyst` dispatch.

It shows only once a bundle run has settled. A failed run's diagnosis is
main's `runs` toolset (`agent.runs_tools.diagnose_run`).
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.results_analyst import run_results_analyst

run_toolset: FunctionToolset[TurnDeps] = FunctionToolset()

_NO_MODEL = "No model is configured for this turn."


def _post_oracle(deps: TurnDeps) -> bool:
    return deps.project is not None and deps.project.stage == "post-oracle"


async def _analyse_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the results analysis until a bundle run has settled."""
    return tool_def if _post_oracle(ctx.deps) else None


@effects.tool(run_toolset, touches=frozenset(), prepare=_analyse_enabled)
async def analyse_results(
    ctx: RunContext[TurnDeps],
    run_id: str,
    primary: str | None = None,
) -> dict[str, Any]:
    """Read a settled scenario set's headline numbers and findings.

    A nested analyst reads each scenario's solved network from the one run
    that carried the set (a pathway's planning horizons each) and computes
    the numbers with pypsa. Returns headline_numbers, the settlement's
    findings, gaps and a plain_summary; it draws no chart. The figures are
    on the boards: each network's Results tab and the run's Results tab.
    Tell the user the headline numbers plainly, scenario against scenario,
    and say in a sentence where the figures are.

    Args:
        run_id: The settled submission's run id, from the resume message.
        primary: The scenario the question is about when it is not the
            reference, by name. Defaults to the reference, the first of
            the set.
    """
    if ctx.deps.model is None:
        return {"error": _NO_MODEL}
    outcome = await run_results_analyst(
        ctx.deps,
        run_id=run_id,
        primary=primary,
        usage=ctx.usage,
        parent_id=ctx.tool_call_id,
    )
    return outcome.model_dump()
