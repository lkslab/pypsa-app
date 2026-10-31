"""Policy registry tools, one table per call.

Each tool reads the turn's bound `Policy` handle and caps rows at `ROW_CAP`.
"""

from typing import Any

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.toolsets import FunctionToolset

from knowledge import Policy, Table
from pypsa_app.backend.agent import effects, family
from pypsa_app.backend.agent.deps import TurnDeps

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="policy")

ROW_CAP = 40

# Country is left off, since the query or `_via` already names it.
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


def available(deps: TurnDeps) -> bool:
    """The policy tools show only when the turn has a policy handle."""
    return deps.policy is not None


instructions = family.instructions(toolset, available)


def _handle(ctx: RunContext[TurnDeps]) -> Policy:
    """The turn's handle, which the gate guarantees whenever a tool is offered."""
    policy = ctx.deps.policy
    assert policy is not None  # noqa: S101 - the toolset hides without a handle
    return policy


def _trim_row(row: dict[str, str]) -> dict[str, str]:
    """A row reduced to the model-facing columns, empty strings dropped."""
    return {
        col: row[col] for col in MODEL_FACING_COLUMNS if col in row and row[col] != ""
    }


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
    with family.model_facing():
        verdicts = _handle(ctx).coverage(country)
    return {
        "country": country.strip().upper(),
        "coverage": dict(verdicts),
        "note": COVERAGE_NOTE,
    }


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
    policy = _handle(ctx)
    canonical: str | None = None
    with family.model_facing():
        if technology is not None:
            canonical = policy.resolve_technology(technology)
            if canonical is None:
                msg = (
                    f"'{technology}' is not a known technology token or alias. "
                    "Pass a taxonomy token (e.g. 'wind_offshore') or one of its "
                    "aliases (e.g. 'offshore')."
                )
                raise ModelRetry(msg)
        rows = policy.query(
            country, table, year=year, technology=canonical, scenario=scenario
        )
    total = len(rows)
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
        "rows": [_trim_row(row) for row in rows[:ROW_CAP]],
        "note": note,
    }
