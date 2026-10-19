"""Policy registry tools over `agent.registry`, ported from zygon's registry.py.

The resolver hands back whole tables, so these tools trim each row to a
model-facing column set and cap it per table.

Two entry points. `prefetch_policy` is the deterministic read a dispatch
makes before the researcher's model runs: coverage plus the rows of the
tables worth reading, narrowed to the technologies at stake, rendered by
`render_prefetch` into the dispatch prompt. It reads every country of a
narrowed study; a study of every country the model covers reads the bloc's
rows (the EU level for pypsa-eur) and counts how many of the model's
countries have national rows collected, since a union of 34 national
registries is no brief. `query_policy_impl` is the researcher's one
follow-up tool, for a table, a technology or a single country the prefetch
did not carry. The consultant itself never queries a table. Both resolve
the same `knowledge_root` as `agent.knowledge_tools`, since the registry
ships inside the same knowledge tree.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic_ai import ModelRetry

from agent_contract.knowledge import ALL_COUNTRIES, Countries, Model, list_countries
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.knowledge_tools import (
    DEFAULT_MODEL,
    knowledge_root,
    normalize_countries,
)
from pypsa_app.backend.agent.registry import (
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
# Each country of a multi-country read keeps at least this many rows.
_MIN_ROWS_PER_COUNTRY = 5

# The bloc whose rows stand in for a study covering every country the model
# has; a model without one gets the national coverage summary alone.
ALL_COUNTRIES_BLOC: dict[Model, str] = {"pypsa-eur": "EU"}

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

# The columns a model may see on a registry row. Country is left off for a
# single-country read, since a row's presence in the query already says
# which country it applies to, or `_via` says which bloc it came from; a
# read over several countries keeps it.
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

    # The codes read: the study's countries, or the bloc code standing in
    # for every country the model covers (empty when the model has none).
    countries: list[str]
    coverage: dict[str, dict[Table, Coverage]]
    # True for a study of every country the model covers: the rows are the
    # bloc's, and `national` counts the model's countries per coverage
    # verdict for each table.
    all_countries: bool = False
    national: dict[Table, dict[Coverage, int]] = field(default_factory=dict)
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


def _trim_row(row: dict[str, str], *, keep_country: bool = False) -> dict[str, str]:
    """A row reduced to the model-facing columns, empty strings dropped."""
    columns = (
        ("country", *MODEL_FACING_COLUMNS) if keep_country else MODEL_FACING_COLUMNS
    )
    return {col: row[col] for col in columns if col in row and row[col] != ""}


def _cap_note(total: int, shown: int) -> str:
    if total <= shown:
        return ""
    return (
        f"Showing the first {shown} of {total} rows. Narrow the query by "
        "technology or year to see the rest."
    )


def _expand_all(root: Path, technologies: list[str]) -> tuple[list[str], list[str]]:
    """The canonical tokens of the named technologies, and the unknown names."""
    tokens: list[str] = []
    unresolved: list[str] = []
    for raw in technologies:
        family = expand_technology(root, raw)
        if not family:
            unresolved.append(raw)
        tokens.extend(t for t in family if t not in tokens)
    return tokens, unresolved


def _national_coverage(
    root: Path, codes: list[str]
) -> dict[Table, dict[Coverage, int]]:
    """How many of `codes` sit at each coverage verdict, per table."""
    counts: dict[Table, dict[Coverage, int]] = {table: {} for table in TABLES}
    for code in codes:
        for table, verdict in coverage(root, code).items():
            counts[table][verdict] = counts[table].get(verdict, 0) + 1
    return counts


async def prefetch_policy(
    deps: TurnDeps,
    countries: Countries,
    technologies: list[str],
    *,
    model: Model = DEFAULT_MODEL,
) -> PolicyPrefetch:
    """Read coverage and the rows worth reading, before the model runs.

    Targets and regulation are read for every dispatch, subsidies only when
    technologies are named, assets never. With technologies the rows are
    narrowed to their expanded families plus the economy-wide rows; a token
    the taxonomy does not know is listed under `unresolved` rather than
    raised, so a bad alias never costs a request. A list of countries is
    read country by country, the row cap shared between them and the
    country column kept; `all` reads the model's bloc (whatever coverage.csv
    says about it, since it rolls up nations only) and counts the model's
    countries per coverage verdict. Raises `RegistryError` when the registry
    is not available.
    """
    root = knowledge_root(deps)
    wanted_countries = normalize_countries(countries)
    tokens, unresolved = _expand_all(root, technologies)
    wanted: tuple[Table, ...] = PREFETCH_TABLES
    if tokens:
        wanted += PREFETCH_WITH_TECHNOLOGIES
    narrow = [*tokens, ECONOMY_WIDE] if tokens else None
    read_all = wanted_countries == ALL_COUNTRIES
    if read_all:
        bloc = ALL_COUNTRIES_BLOC.get(model)
        codes = [bloc] if bloc else []
        national = _national_coverage(root, list_countries(root, model))
    else:
        codes = list(wanted_countries)
        national = {}
    verdicts = {code: coverage(root, code) for code in codes}
    keep_country = read_all or len(codes) > 1
    cap = max(ROW_CAP // len(codes), _MIN_ROWS_PER_COUNTRY) if codes else ROW_CAP
    tables: dict[Table, PrefetchTable] = {}
    for table in wanted:
        readers = (
            codes
            if read_all
            else [code for code in codes if verdicts[code][table] != "missing"]
        )
        if not readers and not read_all:
            continue
        total = 0
        rows: list[dict[str, str]] = []
        present: set[str] = set()
        for code in readers:
            hits = query(root, code, table, technology=narrow)
            total += len(hits)
            rows.extend(_trim_row(r, keep_country=keep_country) for r in hits[:cap])
            present.update(technologies_present(root, code, table))
        tables[table] = PrefetchTable(total=total, rows=rows, present=sorted(present))
    return PolicyPrefetch(
        countries=codes,
        coverage=verdicts,
        all_countries=read_all,
        national=national,
        technologies=tokens,
        unresolved=unresolved,
        tables=tables,
    )


def _row_line(row: dict[str, str]) -> str:
    return " | ".join(f"{k}: {v}" for k, v in row.items())


def _heading(prefetch: PolicyPrefetch) -> str:
    if prefetch.all_countries:
        via = (
            f", read at the {'/'.join(prefetch.countries)} level"
            if prefetch.countries
            else ""
        )
        return f"Registry coverage for every country the model covers{via}:"
    return f"Registry coverage for {', '.join(prefetch.countries)}:"


def _national_line(prefetch: PolicyPrefetch, table: Table) -> str:
    counts = prefetch.national.get(table, {})
    total = sum(counts.values())
    have = total - counts.get("missing", 0)
    detail = ", ".join(
        f"{n} {verdict}" for verdict, n in counts.items() if verdict != "missing" and n
    )
    line = f"national rows collected for {have} of {total} countries"
    return f"{line} ({detail})" if detail else line


def _verdict_line(prefetch: PolicyPrefetch, table: Table) -> str:
    if len(prefetch.countries) == 1:
        return prefetch.coverage[prefetch.countries[0]][table]
    return ", ".join(
        f"{code} {prefetch.coverage[code][table]}" for code in prefetch.countries
    )


def render_prefetch(prefetch: PolicyPrefetch) -> str:
    """The prefetch as the text block a dispatch prompt carries."""
    lines = [_heading(prefetch)]
    for table in TABLES:
        slice_ = prefetch.tables.get(table)
        if prefetch.all_countries:
            read = (
                f"{slice_.total} bloc-level rows match, technologies present: "
                + (", ".join(slice_.present) or "none")
                if slice_ is not None
                else "not read"
            )
            lines.append(f"- {table}: {read}; {_national_line(prefetch, table)}")
            continue
        verdicts = _verdict_line(prefetch, table)
        if slice_ is None:
            collected = any(
                prefetch.coverage[code][table] != "missing"
                for code in prefetch.countries
            )
            how = "not read" if collected else "not collected"
            lines.append(f"- {table}: {verdicts}, {how}")
            continue
        present = ", ".join(slice_.present) or "none"
        lines.append(
            f"- {table}: {verdicts}, {slice_.total} rows match, "
            f"technologies present: {present}"
        )
    if prefetch.technologies:
        lines.append("Rows narrowed to: " + ", ".join(prefetch.technologies))
    if prefetch.unresolved:
        lines.append(
            "Not in the taxonomy (no rows can carry them): "
            + ", ".join(prefetch.unresolved)
        )
    if prefetch.all_countries:
        lines.append(
            "National instruments are not in these rows: call query_policy "
            "with one country code when the question needs a member state's "
            "own law."
        )
    for table, slice_ in prefetch.tables.items():
        lines.append("")
        lines.append(f"{table} rows:")
        if not slice_.rows:
            lines.append("(none match)")
        lines.extend(_row_line(r) for r in slice_.rows)
        note = _cap_note(slice_.total, len(slice_.rows))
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

    `tables` defaults to every table with rows collected for the country, or
    to every table for a bloc code like EU, which coverage.csv never rolls up.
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
        if tables is not None:
            wanted = tables
        else:
            collected = [t for t, v in coverage(root, code).items() if v != "missing"]
            wanted = collected or list(TABLES)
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
            note = _cap_note(total, ROW_CAP)
            if total == 0:
                present = ", ".join(technologies_present(root, code, table)) or "none"
                note = f"No rows match. Technologies present in {table}: {present}."
            out[table] = {
                "total": total,
                "rows": [_trim_row(r) for r in rows[:ROW_CAP]],
                "note": note,
            }
    return {"country": code, "technologies": tokens, "tables": out}
