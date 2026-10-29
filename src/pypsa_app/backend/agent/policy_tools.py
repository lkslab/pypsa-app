"""Policy registry tools over `agent.projections`, one table per call.

They find the turn's knowledge root and turn a registry failure into a retry.
"""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import effects, family, projections
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.knowledge_tools import _knowledge_root, _model_facing
from pypsa_app.backend.agent.registry import Table

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="policy")


def available(deps: TurnDeps) -> bool:
    """The policy tools show on every turn, a missing knowledge root is a retry."""
    del deps
    return True


instructions = family.instructions(toolset, available)


@effects.tool(toolset, touches=frozenset())
async def get_policy_coverage(
    ctx: RunContext[TurnDeps], country: str
) -> dict[str, Any]:
    """Check the policy registry's coverage for a country before querying it.

    Call this only for policy-shaped questions (targets, mandates, subsidies,
    phase-outs), never for "how do I model X". Complete or partial is worth
    querying, seed is thin so say so, and missing means nothing was
    collected for that table, not that the country has no policy.
    """
    root = _knowledge_root(ctx.deps)
    with _model_facing():
        return projections.policy_coverage(root, country)


@effects.tool(toolset, touches=frozenset())
async def query_policy(
    ctx: RunContext[TurnDeps],
    country: str,
    table: Table,
    year: int | None = None,
    technology: str | None = None,
    scenario: str | None = None,
) -> dict[str, Any]:
    """Fetch one policy table's rows for a country, one table per call.

    Filter by year, technology or scenario to keep the answer targeted
    instead of dumping the whole table. An unresolved technology token
    retries with the taxonomy names it accepts. When a row backs a claim in
    the report, cite it as plain language plus a markdown link to its
    source, `[instrument or source name](source_url)`, and track its id in
    an HTML comment right after it, `<!-- refs: <table>.csv <record_id>
    -->`. Never say "registry" or show a record id or file name in the
    visible text.
    """
    root = _knowledge_root(ctx.deps)
    with _model_facing():
        return projections.policy_rows(
            root, country, table, year=year, technology=technology, scenario=scenario
        )
