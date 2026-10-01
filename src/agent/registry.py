"""Query the assistant's policy registry, ported from zygon's registry.py.

The registry is a longitudinal database of national energy targets, assets,
subsidies and regulation, shipped as CSV tables under the knowledge base's
`policy/` tree. This module resolves a
technology alias, brackets a milestone year, ranks scenarios and unions bloc
rows into a member state's query.

Every function is a pure function of a root directory, so the caller is
tested against a fixture tree rather than the real multi-thousand-row
tables. `RegistryError` messages name a table or a country code, never a
filesystem path.
"""

import csv
from collections.abc import Collection
from functools import cache
from pathlib import Path
from typing import Literal, cast

from agent import knowledge

Table = Literal["targets", "assets", "subsidies", "regulation"]
TABLES: tuple[Table, ...] = ("assets", "targets", "subsidies", "regulation")

Coverage = Literal["complete", "partial", "seed", "missing"]
_COVERAGE_VALUES = frozenset({"complete", "partial", "seed", "missing"})

# Bloc kinds unioned into a member state's query by default. `--bloc` opt-in
# for kinds outside this set (e.g. IMO shipping) is not ported.
_UNION_KINDS = frozenset(
    {"supranational_binding", "intergovernmental", "global_instrument"}
)

# Lower rank wins when several scenarios describe the same target group.
_SCEN_RANK = {
    "legislated": 0,
    "binding": 0,
    "adopted": 1,
    "ndc": 1,
    "announced": 2,
    "planned": 2,
    "lts": 2,
    "wam": 3,
    "wem": 4,
    "projection": 5,
    "proposed": 6,
    "indicative": 6,
}

_TARGET_GROUP_KEYS = ("country", "technology", "metric", "unit", "basis")
_COUNTRY_CODE_LEN = 2

# Aggregate taxonomy tokens that name a whole family: a query for one of
# them also matches every token of the named taxonomy group.
_FAMILY_GROUPS = {"renewables": "renewable", "fossil": "fossil", "storage": "storage"}


class RegistryError(Exception):
    """A registry table is unavailable or a country code is malformed.

    The message is client-facing and never carries a filesystem path.
    """


def registry_dir(root: Path) -> Path:
    """The policy registry's tables directory under a knowledge root."""
    return knowledge.policy_dir(root)


def resolve_technology(root: Path, token: str) -> str | None:
    """The canonical technology token for an alias, or None when unknown."""
    amap = _alias_map(_load(root, "technology_taxonomy"))
    return amap.get(token.strip().lower())


def expand_technology(root: Path, token: str) -> list[str]:
    """The canonical token for `token` plus the tokens of its family.

    A family is the tokens prefixed `<canonical>_` (`wind` covers
    `wind_onshore`, `wind_offshore` and `wind_offshore_float`) and, for the
    aggregate tokens in `_FAMILY_GROUPS`, every token of that taxonomy
    group (`renewables` covers solar, the winds, hydro, biomass, ...).
    Empty for an unknown token.
    """
    canonical = resolve_technology(root, token)
    if canonical is None:
        return []
    taxonomy = _load(root, "technology_taxonomy")
    prefix = f"{canonical.lower()}_"
    group = _FAMILY_GROUPS.get(canonical.lower())
    out = [canonical]
    for row in taxonomy:
        name = row["technology"].strip()
        if name == canonical:
            continue
        if name.lower().startswith(prefix) or (
            group is not None and row["group"].strip().lower() == group
        ):
            out.append(name)
    return out


def technologies_present(root: Path, country: str, table: Table) -> list[str]:
    """The distinct technology tokens of a country's rows in one table.

    Bloc rows count, since a query returns them too. Sorted, so the list
    reads the same on every call.
    """
    code = _normalize_country(country)
    rows = _country_filter(root, _load(root, table), code)
    return sorted({r["technology"] for r in rows if r["technology"]})


def coverage(root: Path, country: str) -> dict[Table, Coverage]:
    """The '*' roll-up coverage verdict per table for a country.

    A table with no roll-up row for the country is `missing`, a statement
    rather than a fallthrough.
    """
    code = _normalize_country(country)
    rows = _load(root, "coverage")
    result: dict[Table, Coverage] = {}
    for table in TABLES:
        match = next(
            (
                r
                for r in rows
                if r["record_type"] == table
                and r["country"] == code
                and r["technology_group"] == "*"
            ),
            None,
        )
        result[table] = _as_coverage(match["completeness"]) if match else "missing"
    return result


def query(
    root: Path,
    country: str,
    table: Table,
    *,
    year: int | None = None,
    technology: str | Collection[str] | None = None,
    scenario: str | None = None,
) -> list[dict[str, str]]:
    """Registry rows for a country, filtered and flagged per table semantics.

    Bloc rows that apply to the country are unioned in, tagged `_via` with
    the bloc name. `targets` groups by (country, technology, metric, unit,
    basis), picks the requested (or best-ranked) scenario, then the exact
    year else the bracketing rows flagged `nearest`. `assets`, `subsidies`
    and `regulation` are filtered by their active window when `year` is
    given. `technology` is one already-resolved canonical token or a
    collection of them, any of which a row may carry.
    """
    code = _normalize_country(country)
    rows = _country_filter(root, _load(root, table), code)
    if technology:
        tokens = (
            {technology.lower()}
            if isinstance(technology, str)
            else {t.lower() for t in technology}
        )
        rows = [r for r in rows if r["technology"].lower() in tokens]
    if table == "targets":
        return _select_targets(rows, year, scenario)
    if table == "assets":
        rows = _active_in_year(rows, year, "year", "retire_year")
    elif table == "subsidies":
        rows = _active_in_year(rows, year, "year_start", "year_end")
    elif table == "regulation":
        rows = _active_in_year(rows, year, "year", "sunset_year")
    return [dict(r, _flag="") for r in rows]


def record_ids(root: Path, table: Table) -> frozenset[str]:
    """The `record_id` column of one table, as a set."""
    return frozenset(r["record_id"] for r in _load(root, table))


def _as_coverage(value: str) -> Coverage:
    return cast("Coverage", value) if value in _COVERAGE_VALUES else "missing"


def _normalize_country(country: str) -> str:
    code = country.strip().upper()
    if len(code) != _COUNTRY_CODE_LEN:
        msg = f"'{country}' is not a valid two-letter country code"
        raise RegistryError(msg)
    return code


def _alias_map(taxonomy: tuple[dict[str, str], ...]) -> dict[str, str]:
    amap: dict[str, str] = {}
    for row in taxonomy:
        canon = row["technology"].strip()
        amap[canon.lower()] = canon
        for raw_alias in row["aliases"].split(";"):
            alias = raw_alias.strip().lower()
            if alias:
                amap[alias] = canon
    return amap


def _blocs_for(root: Path, country: str) -> dict[str, str]:
    """The bloc codes whose rows apply to `country`, mapped to their bloc name.

    Empty for a country in no bloc. `EU` and `EU27` are both used as country
    codes on union-level rows, so an `EU27` membership also unlocks `EU` rows.
    """
    out: dict[str, str] = {}
    for row in _load(root, "blocs"):
        if row["member"] not in (country, "*"):
            continue
        if row["kind"] in _UNION_KINDS:
            out[row["bloc"]] = row["bloc_name"]
    if "EU27" in out:
        out["EU"] = out["EU27"]
    return out


def _country_filter(
    root: Path, rows: tuple[dict[str, str], ...], country: str
) -> list[dict[str, str]]:
    """The country's own rows, plus the rows of every bloc it belongs to.

    Inherited rows are tagged `_via` with the bloc name, so a query never
    mistakes a bloc-level row for a national one.
    """
    blocs = _blocs_for(root, country)
    out: list[dict[str, str]] = []
    for row in rows:
        if row["country"] == country:
            out.append(row)
        elif row["country"] in blocs:
            out.append(dict(row, _via=blocs[row["country"]]))
    return out


def _scen_rank(scenario: str) -> int:
    return _SCEN_RANK.get(scenario.strip().lower(), 5)


def _to_int(value: str) -> int | None:
    try:
        return int(float(value))
    except ValueError:
        return None


def _select_targets(
    rows: list[dict[str, str]], year: int | None, scenario: str | None
) -> list[dict[str, str]]:
    """Per group, the requested scenario (or best-ranked), then the exact
    year, else the bracketing rows.
    """
    if scenario:
        rows = [r for r in rows if r["scenario"].lower() == scenario.lower()]
    groups: dict[tuple[str, ...], list[dict[str, str]]] = {}
    for row in rows:
        key = tuple(row[k] for k in _TARGET_GROUP_KEYS)
        groups.setdefault(key, []).append(row)

    out: list[dict[str, str]] = []
    for candidates in groups.values():
        group = candidates
        if not scenario:
            best = min(_scen_rank(r["scenario"]) for r in group)
            group = [r for r in group if _scen_rank(r["scenario"]) == best]
        if year is None:
            out.extend(dict(r, _flag="") for r in group)
            continue
        pairs = [(_to_int(r["year"]), r) for r in group]
        exact = [r for y, r in pairs if y == year]
        if exact:
            out.extend(dict(r, _flag="exact") for r in exact)
            continue
        below = sorted(
            ((y, r) for y, r in pairs if y is not None and y < year),
            key=lambda p: p[0],
        )
        above = sorted(
            ((y, r) for y, r in pairs if y is not None and y > year),
            key=lambda p: p[0],
        )
        bracket = ([below[-1][1]] if below else []) + ([above[0][1]] if above else [])
        out.extend(dict(r, _flag="nearest") for r in bracket)
    return out


def _active_in_year(
    rows: list[dict[str, str]], year: int | None, start_col: str, end_col: str
) -> list[dict[str, str]]:
    if year is None:
        return rows
    keep: list[dict[str, str]] = []
    for row in rows:
        start = _to_int(row.get(start_col, ""))
        end = _to_int(row.get(end_col, ""))
        if (start is None or start <= year) and (end is None or end >= year):
            keep.append(row)
    return keep


def _load(root: Path, name: str) -> tuple[dict[str, str], ...]:
    path = registry_dir(root) / f"{name}.csv"
    try:
        mtime = path.stat().st_mtime
    except OSError as exc:
        msg = f"policy registry table {name} is not available"
        raise RegistryError(msg) from exc
    return _load_cached(path, mtime)


# ponytail: mtime-keyed cache, a rewritten fixture invalidates itself on the
# next call instead of serving a stale read.
@cache
def _load_cached(path: Path, mtime: float) -> tuple[dict[str, str], ...]:  # noqa: ARG001
    with path.open(newline="", encoding="utf-8") as f:
        return tuple(
            {k: (v if v is not None else "") for k, v in row.items()}
            for row in csv.DictReader(f)
        )
