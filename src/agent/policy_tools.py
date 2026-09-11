"""Policy registry tools over `agent.registry`, ported from zygon's registry.py.

The resolver hands back whole tables, so these tools trim each row to a
model-facing column set and cap it per table.

Two entry points. `prefetch_policy` is the deterministic read a dispatch
makes before the researcher's model runs: coverage plus the rows of the
tables worth reading, narrowed to the technologies at stake, rendered by
`render_prefetch` into the dispatch prompt. `query_policy_impl` is the
researcher's one follow-up tool, for a table or a technology the prefetch
did not carry. The consultant itself never queries a table. Both resolve
the same `knowledge_root` as `agent.knowledge_tools`, since the registry
ships inside the same knowledge tree.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from pydantic_ai import ModelRetry

from agent.deps import TurnDeps
from agent.knowledge_tools import knowledge_root
from agent.registry import (
    TABLES,
    Coverage,
    RegistryError,
    Table,
    coverage,
    expand_technology,
    query,
    technologies_present,
)

ROW_CAP = 40

# Economy-wide rows (the GHG target, the framework law) ride along with
# every technology-narrowed read: they frame any study.
ECONOMY_WIDE = "ALL"

# The tables a dispatch reads before the model runs. Assets are never
# prefetched: the existing fleet is rarely load-bearing for a study
# question, and `query_policy` still reaches it on demand.
PREFETCH_TABLES: tuple[Table, ...] = ("targets", "regulation")
# Read only when the dispatch names technologies; otherwise it is a
# country-wide dump.
PREFETCH_WITH_TECHNOLOGIES: tuple[Table, ...] = ("subsidies",)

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


@dataclass(frozen=True)
class PrefetchTable:
    """One table's prefetched slice: the trimmed rows and what the table holds."""

    total: int
    rows: list[dict[str, str]]
    # Every technology token the country's rows carry, filtered or not, so
    # the model knows what a wider query could reach.
    present: list[str]


@dataclass(frozen=True)
class PolicyPrefetch:
    """What a dispatch read from the registry before the model ran."""

    country: str
    coverage: dict[Table, Coverage]
    # The canonical tokens the rows were narrowed to (families expanded),
    # empty when the dispatch named none and the tables were read whole.
    technologies: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    tables: dict[Table, PrefetchTable] = field(default_factory=dict)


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


def _cap_note(total: int) -> str:
    if total <= ROW_CAP:
        return ""
    return (
        f"Showing the first {ROW_CAP} of {total} rows. Narrow the query by "
        "technology or year to see the rest."
    )


async def prefetch_policy(
    deps: TurnDeps, country: str, technologies: list[str]
) -> PolicyPrefetch:
    """Read coverage and the rows worth reading, before the model runs.

    Targets and regulation are read for every dispatch, subsidies only when
    technologies are named, assets never. With technologies the rows are
    narrowed to their expanded families plus the economy-wide rows; a token
    the taxonomy does not know is listed under `unresolved` rather than
    raised, so a bad alias never costs a request. Raises `RegistryError`
    when the registry is not available.
    """
    root = knowledge_root(deps)
    code = country.strip().upper()
    verdicts = coverage(root, code)
    tokens: list[str] = []
    unresolved: list[str] = []
    for raw in technologies:
        family = expand_technology(root, raw)
        if not family:
            unresolved.append(raw)
        tokens.extend(t for t in family if t not in tokens)
    wanted: tuple[Table, ...] = PREFETCH_TABLES
    if tokens:
        wanted += PREFETCH_WITH_TECHNOLOGIES
    narrow = [*tokens, ECONOMY_WIDE] if tokens else None
    tables: dict[Table, PrefetchTable] = {}
    for table in wanted:
        if verdicts[table] == "missing":
            continue
        rows = query(root, code, table, technology=narrow)
        tables[table] = PrefetchTable(
            total=len(rows),
            rows=[_trim_row(r) for r in rows[:ROW_CAP]],
            present=technologies_present(root, code, table),
        )
    return PolicyPrefetch(
        country=code,
        coverage=verdicts,
        technologies=tokens,
        unresolved=unresolved,
        tables=tables,
    )


def _row_line(row: dict[str, str]) -> str:
    return " | ".join(f"{k}: {v}" for k, v in row.items())


def render_prefetch(prefetch: PolicyPrefetch) -> str:
    """The prefetch as the text block a dispatch prompt carries."""
    lines = [f"Registry coverage for {prefetch.country}:"]
    for table in TABLES:
        verdict = prefetch.coverage[table]
        slice_ = prefetch.tables.get(table)
        if slice_ is None:
            how = "not collected" if verdict == "missing" else "not read"
            lines.append(f"- {table}: {verdict}, {how}")
            continue
        present = ", ".join(slice_.present) or "none"
        lines.append(
            f"- {table}: {verdict}, {slice_.total} rows match, "
            f"technologies present: {present}"
        )
    if prefetch.technologies:
        lines.append("Rows narrowed to: " + ", ".join(prefetch.technologies))
    if prefetch.unresolved:
        lines.append(
            "Not in the taxonomy (no rows can carry them): "
            + ", ".join(prefetch.unresolved)
        )
    for table, slice_ in prefetch.tables.items():
        lines.append("")
        lines.append(f"{table} rows:")
        if not slice_.rows:
            lines.append("(none match)")
        lines.extend(_row_line(r) for r in slice_.rows)
        note = _cap_note(slice_.total)
        if note:
            lines.append(note)
    return "\n".join(lines)


async def query_policy_impl(
    deps: TurnDeps,
    country: str,
    *,
    tables: list[Table] | None,
    technologies: list[str] | None,
    year: int | None,
    scenario: str | None,
) -> dict[str, Any]:
    """Rows of one or more policy tables for a country, trimmed and capped.

    `tables` defaults to every table with rows collected for the country.
    Each technology is expanded to its family; an unknown token is a retry
    naming what the taxonomy accepts. A table that yields nothing says
    which technologies its rows do carry, so the next call is informed.
    """
    root = knowledge_root(deps)
    code = country.strip().upper()
    tokens: list[str] = []
    with _model_facing():
        for raw in technologies or []:
            family = expand_technology(root, raw)
            if not family:
                msg = (
                    f"'{raw}' is not a known technology token or alias. "
                    "Pass a taxonomy token (e.g. 'wind_offshore') or one of its "
                    "aliases (e.g. 'offshore')."
                )
                raise ModelRetry(msg)
            tokens.extend(t for t in family if t not in tokens)
        wanted = (
            tables
            if tables is not None
            else [t for t, v in coverage(root, code).items() if v != "missing"]
        )
        out: dict[str, Any] = {}
        for table in wanted:
            rows = query(
                root,
                code,
                table,
                year=year,
                technology=tokens or None,
                scenario=scenario,
            )
            total = len(rows)
            note = _cap_note(total)
            if total == 0:
                present = ", ".join(technologies_present(root, code, table)) or "none"
                note = f"No rows match. Technologies present in {table}: {present}."
            out[table] = {
                "total": total,
                "rows": [_trim_row(r) for r in rows[:ROW_CAP]],
                "note": note,
            }
    return {"country": code, "technologies": tokens, "tables": out}
