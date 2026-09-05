"""Policy registry tools over `agent.registry`, ported from zygon's registry.py.

The resolver hands back whole tables, unfiltered and full of columns the
model has no use for. These tools decide what the model is allowed to see,
under CONTEXT.md's policy discipline: coverage comes first, and only for a
policy-shaped question (targets, mandates, subsidies, phase-outs, not "how
do I model X"). One table per call, never a dump, so rows are trimmed to a
model-facing column set and capped. In the report a cited row is plain
language plus a markdown link to its source, `[instrument or source
name](source_url)`, with the record id tracked in a machine-facing HTML
comment right after it; the words "registry", "record_id" and "csv" never
appear in visible text.

The whole toolset is hidden when the turn carries no knowledge config, using
the same `ensure_root` and readiness cache as `agent.knowledge_tools`, since
the registry ships inside the same knowledge checkout.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from agent.deps import TurnDeps
from agent.knowledge_tools import ensure_root
from agent.registry import RegistryError, Table, coverage, query, resolve_technology

ROW_CAP = 40

# The columns a model may see on a registry row. Country is left off on
# purpose, since a row's presence in a country's query already says which
# country it applies to, or `_via` says which bloc it came from instead.
MODEL_FACING_COLUMNS: tuple[str, ...] = (
    "record_id",
    "technology",
    "model_carrier",
    "year",
    "scenario",
    "value",
    "unit",
    "basis",
    "scope_note",
    "instrument_name",
    "mechanism",
    "type",
    "status",
    "capacity_value",
    "capacity_unit",
    "support_value",
    "support_unit",
    "source",
    "source_url",
    "confidence",
    "notes",
    "_via",
    "_flag",
)

COVERAGE_NOTE = (
    "complete or partial: the table has rows worth querying. seed: coverage "
    "is thin, say so rather than treating it as complete. missing: nothing "
    "was collected for that table, say the country has no rows here, never "
    "that the country has no policy."
)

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


def _trim_row(row: dict[str, str]) -> dict[str, str]:
    """A row reduced to the model-facing columns, empty strings dropped."""
    return {
        col: row[col] for col in MODEL_FACING_COLUMNS if col in row and row[col] != ""
    }


async def get_policy_coverage_impl(deps: TurnDeps, country: str) -> dict[str, Any]:
    """The country's per-table coverage verdicts, and how to read them."""
    root = await ensure_root(deps)
    with _model_facing():
        verdicts = coverage(root, country)
    return {
        "country": country.strip().upper(),
        "coverage": dict(verdicts),
        "note": COVERAGE_NOTE,
    }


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
    root = await ensure_root(deps)
    canonical: str | None = None
    with _model_facing():
        if technology is not None:
            canonical = resolve_technology(root, technology)
            if canonical is None:
                msg = (
                    f"'{technology}' is not a known technology token or alias. "
                    "Pass a taxonomy token (e.g. 'wind_offshore') or one of its "
                    "aliases (e.g. 'offshore')."
                )
                raise ModelRetry(msg)
        rows = query(
            root, country, table, year=year, technology=canonical, scenario=scenario
        )
    total = len(rows)
    trimmed = [_trim_row(row) for row in rows[:ROW_CAP]]
    note = ""
    if total > ROW_CAP:
        note = (
            f"Showing the first {ROW_CAP} of {total} rows. Narrow the query by "
            "technology or year to see the rest."
        )
    return {
        "country": country.strip().upper(),
        "table": table,
        "technology": canonical,
        "total": total,
        "rows": trimmed,
        "note": note,
    }


@policy_toolset.tool(prepare=_policy_enabled)
async def get_policy_coverage(
    ctx: RunContext[TurnDeps], country: str
) -> dict[str, Any]:
    """Check the policy registry's coverage for a country before querying it.

    Call this only for policy-shaped questions (targets, mandates, subsidies,
    phase-outs), never for "how do I model X". Read the verdict per table:
    complete or partial is worth querying, seed is thin (say so), missing
    means nothing was collected for that table, not that the country has no
    policy.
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
    instead of dumping the whole table; an unresolved technology token
    retries with the taxonomy names it accepts. When a row backs a claim in
    the report, cite it as plain language plus a markdown link to its
    source, `[instrument or source name](source_url)`, and track its id in an
    HTML comment right after: `<!-- refs: <table>.csv <record_id> -->`. Never
    say "registry" or show a record id or file name in the visible text.
    """
    return await query_policy_impl(
        ctx.deps,
        country,
        table,
        year=year,
        technology=technology,
        scenario=scenario,
    )
