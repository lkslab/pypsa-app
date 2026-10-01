"""Policy registry tools over `agent.projections`.

The registry hands back whole tables, and the projections trim each row to a
model-facing column set and cap it, one table per call. These tools are the
thin layer that finds the turn's knowledge root and turns a registry failure
into a retry.

The toolset is hidden when the turn carries no knowledge config, since the
registry ships inside the same knowledge tree.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent import projections
from agent.deps import TurnDeps
from agent.knowledge_tools import knowledge_root
from agent.registry import RegistryError, Table

policy_toolset: FunctionToolset[TurnDeps] = FunctionToolset()


async def _policy_enabled(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Hide the policy tools unless the turn carries a knowledge config."""
    return tool_def if ctx.deps.knowledge is not None else None


@contextmanager
def _model_facing() -> Iterator[None]:
    """Turn a registry failure into a retry the model can act on.

    `RegistryError` messages are written for the model, naming a table or a
    country code and carrying no path, so they are passed through verbatim.
    """
    try:
        yield
    except RegistryError as e:
        raise ModelRetry(str(e)) from e


async def get_policy_coverage_impl(deps: TurnDeps, country: str) -> dict[str, Any]:
    """The country's per-table coverage verdicts, and how to read them."""
    root = knowledge_root(deps)
    with _model_facing():
        return projections.policy_coverage(root, country)


async def query_policy_impl(
    deps: TurnDeps,
    country: str,
    table: Table,
    *,
    year: int | None,
    technology: str | None,
    scenario: str | None,
) -> dict[str, Any]:
    """One policy table's rows for a country, trimmed and capped."""
    root = knowledge_root(deps)
    with _model_facing():
        return projections.policy_rows(
            root, country, table, year=year, technology=technology, scenario=scenario
        )


@policy_toolset.tool(prepare=_policy_enabled)
async def get_policy_coverage(
    ctx: RunContext[TurnDeps], country: str
) -> dict[str, Any]:
    """Check the policy registry's coverage for a country before querying it.

    Call this only for policy-shaped questions (targets, mandates, subsidies,
    phase-outs), never for "how do I model X". Complete or partial is worth
    querying, seed is thin so say so, and missing means nothing was
    collected for that table, not that the country has no policy.
    """
    return await get_policy_coverage_impl(ctx.deps, country)


@policy_toolset.tool(prepare=_policy_enabled)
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
    return await query_policy_impl(
        ctx.deps,
        country,
        table,
        year=year,
        technology=technology,
        scenario=scenario,
    )
