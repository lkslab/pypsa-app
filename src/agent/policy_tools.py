"""Policy registry tools over `agent.registry`, ported from zygon's registry.py.

The resolver hands back whole tables, so these tools trim each row to a
model-facing column set and cap it, one table per call.

These are the implementations behind the policy researcher's tools
(`agent.policy_researcher`); the consultant itself never queries a table.
They use the same `ensure_root` and readiness cache as `agent.knowledge_tools`,
since the registry ships inside the same knowledge checkout.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from pydantic_ai import ModelRetry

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
