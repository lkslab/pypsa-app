"""The compile_bundle tool: the consultant's one way to get bundle.yaml written.

Dispatches the nested Runner (`agent.runner`) with a brief and hands the
outer model its typed brief. Visible from pre-bundle on, the same gate as
`submit_bundle`: nothing about a bundle exists before the specs'
pre-bundle keys stand. The consultant itself never writes bundle.yaml;
`submit_bundle` stays its own call, after the user confirms the relayed
brief.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.diagnostician import Fix
from pypsa_app.backend.agent.runner import Purpose, run_runner

runner_toolset: FunctionToolset[TurnDeps] = FunctionToolset()

_NO_MODEL = "No model is configured for this turn."


async def _runner_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the dispatch until the study leaves scoping."""
    project = ctx.deps.project
    return tool_def if project is not None and project.stage != "scoping" else None


@effects.tool(runner_toolset, touches=frozenset(), prepare=_runner_enabled)
async def compile_bundle(
    ctx: RunContext[TurnDeps],
    brief: str,
    purpose: Purpose = "initial",
    fix: Fix | None = None,
    source_run_id: str | None = None,
) -> dict[str, Any]:
    """Have the Runner write bundle.yaml and return the brief to relay.

    Never write bundle.yaml yourself.

    A nested Runner reads specs.yaml and the cards it names, writes the
    bundle (iteration 1 at pre-bundle, a new iteration afterwards), works
    down the referee's verdict, previews the fold and returns BundleBrief:
    frame, common_changes, scenarios (each case's changes with their
    citations), methods, notes_handled, targets, sharing_policy with
    sharing_reason, open_findings and a plain_summary. Relay it in plain
    words, get the user's confirmation, then call submit_bundle. A
    BundleFailure names a specs key to settle first: settle it with the
    user and dispatch again.

    Args:
        brief: What the conversation settled that the specs does not
            hold: the user's words on what each scenario tests, a lever
            asked for by name, an agreed fact the runs must respect, and
            for a later iteration what changed and why.
        purpose: initial for the first bundle; fix to record a confirmed
            diagnostician fix; refinement (the same question, done right)
            or sensitivity (a new case beside the settled set) for a user
            request, once the specs holds the change.
        fix: The diagnostician's fix, verbatim, when purpose is fix.
        source_run_id: The failed run's id, when purpose is fix.
    """
    if ctx.deps.model is None:
        return {"error": _NO_MODEL}
    outcome = await run_runner(
        ctx.deps,
        brief=brief,
        purpose=purpose,
        fix=fix,
        source_run_id=source_run_id,
        usage=ctx.usage,
        parent_id=ctx.tool_call_id,
    )
    return outcome.model_dump()
