"""The techno-economic sign-off figure: the costs the optimiser will be told.

The consultant used to sign off techno-economics as a text checklist the
user could only rubber-stamp. This module draws them instead: it reads the
raw technology-data costs table the workflow retrieves (`costs_{horizon}.csv`,
long format), applies the workflow's `costs:` config block the way pypsa-eur's
`process_cost_data.prepare_costs` does (unit conversion, fill values, config
overwrites, the annuity into capital_cost, fuel into marginal_cost) and
renders a `figure.json` the chat shows inline, with the numbers beside it
for the consultant to quote. No network file is needed: the CSV is looked
up in the checkout, then in the app's cache under `.pypsa-app/`, then
fetched from the URL the workflow's `data/versions.csv` names.

What the chart shows for a study (which rows, their sector blocks, how
their efficiencies read) is a plan from `assumptions_plan`: the default one
from the config and the tracker's sectors, or a planner's refinement
validated against the tables. The tracker's `assumptions` entries (values
the user changed) are applied on top and marked in the hover; capacity
factor ranges come from the checkout's renewable profiles when a run has
built them (`renewable_profiles`).
"""

from __future__ import annotations

import csv
import difflib
import json
import logging
import math
import re
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
import pandas as pd

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.referee.tracker import settled_entries
from pypsa_app.backend.services.agent import figure_templates
from pypsa_app.backend.services.agent.assumptions_plan import (
    RAW_ATTRS,
    TECH_MAP,
    catalogue_rows,
    default_plan,
    default_technologies,
    explicit_plan,
    known_rows,
    template_args,
    validate_plan,
)
from pypsa_app.backend.services.agent.figures import store_figure
from pypsa_app.backend.services.agent.model_profile import effective_config
from pypsa_app.backend.services.agent.renewable_profiles import capacity_factors
from pypsa_app.backend.services.project_workdir import (
    ensure_app_dir,
    has_workflow_clone,
    project_dir,
    session_dir,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.agent import AgentAssumptionsPlan

__all__ = [
    "TECH_MAP",
    "AssumptionsError",
    "build_assumptions_figure",
    "default_technologies",
    "prepare_costs_table",
    "show_assumptions",
    "show_assumptions_catalogue",
]

log = logging.getLogger(__name__)

FIGURE_NAME = "fig-assumptions"
_FETCH_TIMEOUT_S = 60.0
_SOURCE_MAX_CHARS = 160
_RAW_ATTRS = RAW_ATTRS


class AssumptionsError(DomainError):
    """The assumptions figure could not be drawn. Client-facing."""

    status_code = 409


# ── the costs table ───────────────────────────────────────────────────────


def dataset_entry(workdir: Path, cfg: dict[str, Any]) -> dict[str, str]:
    """The `costs` row of the workflow's data/versions.csv the config selects.

    Mirrors `rules/common.smk::dataset_version`: same dataset and source,
    the exact version or the row tagged `latest`, supported only.
    """
    wanted = (cfg.get("data") or {}).get("costs") or {}
    source = str(wanted.get("source") or "archive")
    version = str(wanted.get("version") or "latest")
    versions = workdir / "data" / "versions.csv"
    try:
        with versions.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
    except OSError as e:
        msg = (
            "The workflow checkout has no data/versions.csv, so the cost data "
            "cannot be located"
        )
        raise AssumptionsError(msg) from e
    for row in rows:
        tags = {t.strip() for t in row.get("tags", "").split()}
        if row.get("dataset") != "costs" or row.get("source") != source:
            continue
        if "supported" not in tags:
            continue
        if version == "latest" and "latest" not in tags:
            continue
        if version != "latest" and row.get("version") != version:
            continue
        return {"source": source, "version": row["version"], "url": row["url"]}
    msg = f"No supported costs dataset for source {source!r} at version {version!r}"
    raise AssumptionsError(msg)


def cost_year(cfg: dict[str, Any], horizon: int) -> int:
    """The year the costs are read for: `costs.year` when set, else the horizon."""
    return int((cfg.get("costs") or {}).get("year") or horizon)


def _fetch_bytes(url: str) -> bytes:
    response = httpx.get(url, timeout=_FETCH_TIMEOUT_S, follow_redirects=True)
    response.raise_for_status()
    return response.content


def locate_costs_csv(
    workdir: Path,
    cache_dir: Path,
    entry: dict[str, str],
    year: int,
    *,
    fetch: Callable[[str], bytes] | None = None,
) -> Path:
    """The raw costs CSV for one cost year: checkout, then cache, then fetched.

    The checkout path is the one `retrieve_cost_data` writes
    (`data/costs/<source>/<version>/costs_<year>.csv`); the cache lives under
    the app-owned dir so a registered directory is never littered. A fetch
    lands atomically, so a failed download leaves nothing half-written.
    """
    name = f"costs_{year}.csv"
    in_checkout = workdir / "data" / "costs" / entry["source"] / entry["version"] / name
    if in_checkout.is_file():
        return in_checkout
    cached = cache_dir / "costs" / entry["version"] / name
    if cached.is_file():
        return cached
    url = f"{entry['url'].rstrip('/')}/{name}"
    try:
        data = (fetch or _fetch_bytes)(url)
    except httpx.HTTPError as e:
        msg = (
            f"Could not fetch the cost assumptions for {year} "
            f"(technology-data {entry['version']}): {e}"
        )
        raise AssumptionsError(msg) from e
    cached.parent.mkdir(parents=True, exist_ok=True)
    tmp = cached.with_name(f"{cached.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(data)
        tmp.replace(cached)
    finally:
        tmp.unlink(missing_ok=True)
    return cached


def _annuity(lifetime: pd.Series, rate: pd.Series) -> pd.Series:
    """pypsa-eur's `calculate_annuity`: r / (1 - (1 + r)^-n), 1/n at r = 0."""
    with_rate = rate / (1.0 - 1.0 / (1.0 + rate) ** lifetime)
    return with_rate.where(rate > 0, 1.0 / lifetime)


def _apply_overwrites(
    table: pd.DataFrame, overwrites: dict[str, Any], attrs: tuple[str, ...]
) -> None:
    """Config `overwrites` onto the table, in place; a raw attribute overwritten
    counts as provided."""
    for attr in attrs:
        values = overwrites.get(attr)
        if not values:
            continue
        series = pd.Series(values, dtype=float)
        idx = series.index.intersection(table.index)
        table.loc[idx, attr] = series.loc[idx]
        if f"has_{attr}" in table.columns:
            table.loc[idx, f"has_{attr}"] = True


def prepare_costs_table(raw: pd.DataFrame, costs_cfg: dict[str, Any]) -> pd.DataFrame:
    """One technology per row with the raw attributes and the derived costs.

    A port of `process_cost_data.prepare_costs` without the storage bundles
    and the custom-costs file: units to MW and EUR, one column per parameter,
    the config's fill values and overwrites, then capital_cost (annuity plus
    FOM on the investment) and marginal_cost (VOM plus fuel over efficiency).
    The result also keeps `investment_unit` and `source` for the figure.
    """
    df = raw.copy()
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    df["unit"] = df["unit"].fillna("").astype(str)
    df["investment_unit"] = df["unit"]
    df.loc[df["unit"].str.contains("/kW"), "value"] *= 1e3
    df.loc[df["unit"].str.contains("/GW"), "value"] /= 1e3
    df = df.drop_duplicates(subset=["technology", "parameter"], keep="last")
    # Mirrors pypsa-eur's unstack; pivot_table would drop the all-NaN cells
    # that the fill values are meant to land in.
    table = (
        df.set_index(["technology", "parameter"])["value"]  # noqa: PD010
        .unstack("parameter")
        .groupby("technology")
        .sum(min_count=1)
    )
    investment_rows = df[df["parameter"] == "investment"].set_index("technology")
    fill_values = dict(costs_cfg.get("fill_values") or {})
    for attr in (*_RAW_ATTRS, "discount rate"):
        if attr not in table.columns:
            table[attr] = float("nan")
    # Which cells the data (or an overwrite) actually provides, before the
    # fill values paper over the gaps: the figure draws no bar for a fill.
    for attr in _RAW_ATTRS:
        table[f"has_{attr}"] = table[attr].notna()
    table = table.fillna(fill_values)
    overwrites = dict(costs_cfg.get("overwrites") or {})
    for key in ("capital_cost", "marginal_cost"):
        if costs_cfg.get(key):
            overwrites[key] = costs_cfg[key]
    _apply_overwrites(table, overwrites, _RAW_ATTRS)
    _derive_costs(table)
    table = table.rename(index={"solar-utility single-axis tracking": "solar-hsat"})
    _apply_overwrites(table, overwrites, ("capital_cost", "marginal_cost"))
    table["investment_unit"] = investment_rows["investment_unit"].reindex(table.index)
    table["source"] = (
        investment_rows.get("source", pd.Series(dtype=str))
        .reindex(table.index)
        .fillna("")
        .astype(str)
        .str.slice(0, _SOURCE_MAX_CHARS)
    )
    return table


def _derive_costs(table: pd.DataFrame) -> None:
    """capital_cost and marginal_cost from the raw attributes, in place.

    The gas turbines take the gas row's fuel price; solar takes the
    utility-scale row's capital cost, as pypsa-eur does.
    """
    factor = _annuity(table["lifetime"], table["discount rate"]) + table["FOM"] / 100.0
    table["capital_cost"] = factor * table["investment"]
    if "gas" in table.index:
        for tech in ("OCGT", "CCGT"):
            if tech in table.index:
                table.loc[tech, "fuel"] = table.loc["gas", "fuel"]
                table.loc[tech, "has_fuel"] = bool(table.loc["gas", "has_fuel"])
    table["marginal_cost"] = table["VOM"] + table["fuel"] / table["efficiency"]
    if "solar" in table.index and "solar-utility" in table.index:
        table.loc["solar", "capital_cost"] = table.loc["solar-utility", "capital_cost"]


# ── the user's changes ────────────────────────────────────────────────────

# A tracker `assumptions` entry: "<technology> <parameter> <value> <unit>
# (<horizon>)", the horizon optional (every horizon then).
_OVERRIDE_RE = re.compile(
    r"^\s*(?P<tech>.+?)\s+(?P<attr>investment|efficiency|lifetime|FOM|VOM|fuel)\s+"
    r"(?P<value>-?\d+(?:[.,]\d+)?)\s*(?P<unit>[^()]*?)\s*(?:\((?P<horizon>\d{4})\))?\s*$"
)


@dataclass(frozen=True)
class Override:
    """One value the user changed, as the tracker records it."""

    entry: str
    technology: str
    attribute: str
    value: float
    unit: str
    horizon: int | None


def parse_overrides(entries: Any) -> tuple[list[Override], list[str]]:
    """The tracker's assumptions entries, parsed; the rest named as ignored."""
    parsed: list[Override] = []
    ignored: list[str] = []
    for raw in entries if isinstance(entries, list) else []:
        entry = str(raw)
        match = _OVERRIDE_RE.match(entry)
        if match is None:
            ignored.append(
                f"Ignored assumption {entry!r}: expected "
                "'<technology> <parameter> <value> <unit> (<horizon>)'"
            )
            continue
        horizon = match.group("horizon")
        parsed.append(
            Override(
                entry=entry,
                technology=match.group("tech"),
                attribute=match.group("attr"),
                value=float(match.group("value").replace(",", ".")),
                unit=match.group("unit").strip(),
                horizon=int(horizon) if horizon else None,
            )
        )
    return parsed, ignored


def _table_value(override: Override) -> float:
    """The override in the table's units (EUR/MW, like the preparation)."""
    if override.attribute != "investment":
        return override.value
    if "/kW" in override.unit:
        return override.value * 1e3
    if "/GW" in override.unit:
        return override.value / 1e3
    return override.value


def _shown_value(attribute: str, value: float) -> str:
    shown = value / 1e3 if attribute == "investment" else value
    return f"{shown:g}"


def apply_overrides(
    tables: dict[int, pd.DataFrame], overrides: list[Override]
) -> tuple[dict[str, dict[str, str]], list[str]]:
    """The user's changes onto the tables, in place; the hover details per
    horizon and technology, and the entries that matched nothing."""
    details: dict[str, dict[str, str]] = {}
    ignored: list[str] = []
    for override in overrides:
        horizons = [override.horizon] if override.horizon is not None else list(tables)
        touched = False
        for horizon in horizons:
            table = tables.get(horizon)
            if table is None or override.technology not in table.index:
                continue
            attr = override.attribute
            previous = _number(table.loc[override.technology, attr])
            source = str(table.loc[override.technology].get("source") or "")
            table.loc[override.technology, attr] = _table_value(override)
            table.loc[override.technology, f"has_{attr}"] = True
            _derive_costs(table)
            was = "unset" if previous is None else _shown_value(attr, previous)
            detail = f"{attr} changed by you from {was}"
            if source:
                detail += f" ({source})"
            details.setdefault(str(horizon), {})[override.technology] = detail
            touched = True
        if not touched:
            ignored.append(
                f"Ignored assumption {override.entry!r}: no such technology "
                "or horizon in the cost data"
            )
    return details, ignored


# ── the figure ────────────────────────────────────────────────────────────


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(number) else number


def technology_numbers(table: pd.DataFrame, tech: str) -> dict[str, float | str | None]:
    """One technology's assumptions as the figure's row and the brief's numbers."""
    row = table.loc[tech]
    investment = _number(row.get("investment"))
    return {
        "capex_eur_per_kw": None if investment is None else investment / 1e3,
        "efficiency": _number(row.get("efficiency")),
        "lifetime_years": _number(row.get("lifetime")),
        "fuel_eur_per_mwh_th": _number(row.get("fuel")),
        "fom_pct_per_year": _number(row.get("FOM")),
        "vom_eur_per_mwh": _number(row.get("VOM")),
        "capital_cost_eur_per_mw_a": _number(row.get("capital_cost")),
        "marginal_cost_eur_per_mwh": _number(row.get("marginal_cost")),
        "source": str(row.get("source") or ""),
    }


# A storage's charging and discharging technologies in the cost table, the
# source of its per-kW investment (their mean) and its round trip (their
# efficiencies multiplied).
STORAGE_LINKS: dict[str, figure_templates.StorageLink] = {
    "battery storage": ("battery inverter", "battery inverter"),
    "hydrogen storage underground": ("electrolysis", "fuel cell"),
    "hydrogen storage tank type 1": ("electrolysis", "fuel cell"),
}


# The fuel a technology burns, in the cost table's names; a technology not
# listed is booked under its own name (the fuel rows themselves).
FUEL_OF: dict[str, str] = {
    "CCGT": "gas",
    "OCGT": "gas",
    "central gas boiler": "gas",
    "decentral gas boiler": "gas",
    "central gas CHP": "gas",
    "nuclear": "uranium",
    "coal": "coal",
    "lignite": "lignite",
    "oil": "oil",
}


def build_assumptions_figure(
    tables: dict[int, pd.DataFrame],
    technologies: list[str],
    capacity_factors: dict[str, figure_templates.CapacityFactor] | None = None,
    *,
    efficiencies: dict[str, figure_templates.Efficiency] | None = None,
    sectors: dict[str, str] | None = None,
    details: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """The assumptions figure over the prepared tables: the template's chart."""
    return figure_templates.assumptions(
        tables,
        technologies,
        capacity_factors,
        efficiencies=efficiencies,
        sectors=sectors,
        storage_links=STORAGE_LINKS,
        fuel_of=FUEL_OF,
        details=details,
    )


def _caption(
    technologies: list[str], groups: list[str], horizons: list[int], source: str
) -> str:
    years = ", ".join(str(h) for h in horizons)
    blocks = f", in {', '.join(groups)} blocks" if len(groups) > 1 else ""
    return (
        f"Techno-economic assumptions the run will use for {years}: investment, "
        f"efficiency and fuel cost per technology{blocks}, from {source} with "
        f"the workflow's cost config applied ({len(technologies)} technologies)."
    )


# ── the service ───────────────────────────────────────────────────────────


@dataclass
class _Study:
    """A session's cost data: the prepared tables per horizon and where from."""

    workdir: Path
    cfg: dict[str, Any]
    entries: dict[str, Any]
    horizons: list[int]
    tables: dict[int, pd.DataFrame]
    source: str


def _tracker_entries(project: Project, session_id: uuid.UUID) -> dict[str, Any]:
    tracker = session_dir(project, session_id) / "tracker.yaml"
    return settled_entries(tracker.read_text()) if tracker.is_file() else {}


def _study_horizons(entries: dict[str, Any], cfg: dict[str, Any]) -> list[int]:
    """The tracker's settled planning_horizons, else the config's."""
    settled = entries.get("planning_horizons")
    horizons = settled if isinstance(settled, list) else cfg.get("planning_horizons")
    if isinstance(horizons, int):
        horizons = [horizons]
    return [int(h) for h in horizons or []] or [2050]


def _load_study(
    project: Project,
    session_id: uuid.UUID,
    horizons: list[int] | None,
    fetch: Callable[[str], bytes] | None,
) -> _Study:
    if not has_workflow_clone(project):
        msg = "The project has no workflow checkout yet; create the workspace first"
        raise AssumptionsError(msg)
    workdir = project_dir(project)
    cfg = effective_config(workdir, "")
    entry = dataset_entry(workdir, cfg)
    entries = _tracker_entries(project, session_id)
    years = horizons or _study_horizons(entries, cfg)
    cache_dir = ensure_app_dir(project) / "cache"
    tables: dict[int, pd.DataFrame] = {}
    for horizon in years:
        path = locate_costs_csv(
            workdir, cache_dir, entry, cost_year(cfg, horizon), fetch=fetch
        )
        raw = pd.read_csv(path)
        tables[horizon] = prepare_costs_table(raw, cfg.get("costs") or {})
    return _Study(
        workdir=workdir,
        cfg=cfg,
        entries=entries,
        horizons=years,
        tables=tables,
        source=f"technology-data {entry['version']} ({entry['source']})",
    )


def _check_known(tables: dict[int, pd.DataFrame], wanted: list[str]) -> list[str]:
    """The consultant's list, refused with hints when a name is not a row."""
    known = known_rows(tables)
    unknown = [tech for tech in wanted if tech not in known]
    if unknown:
        hints = []
        for tech in unknown:
            close = difflib.get_close_matches(tech, known, n=3)
            hints.append(
                f"{tech!r}" + (f" (did you mean {', '.join(close)}?)" if close else "")
            )
        msg = "Unknown technologies in the cost data: " + "; ".join(hints)
        raise AssumptionsError(msg, status_code=422)
    return list(dict.fromkeys(wanted))


def show_assumptions(
    project: Project,
    session_id: uuid.UUID,
    *,
    technologies: list[str] | None,
    horizons: list[int] | None,
    plan: AgentAssumptionsPlan | None = None,
    max_bytes: int,
    fetch: Callable[[str], bytes] | None = None,
) -> dict[str, Any]:
    """Draw and store the assumptions figure for a session; the tool's result.

    Returns the stored figure's reference (the keys a `figure` event carries)
    plus the source, the horizons, the technologies, the plan drawn, the
    notes (what a posted plan lost, which tracker assumptions were ignored)
    and the numbers per horizon and technology, so the consultant speaks
    numbers, not a picture. A consultant-given technology list wins over a
    plan; without either, the default plan for the tracker's sectors.
    """
    study = _load_study(project, session_id, horizons, fetch)
    tables = study.tables
    notes: list[str] = []
    if technologies is not None:
        effective = explicit_plan(_check_known(tables, technologies), tables)
    else:
        base = default_plan(study.cfg, tables, sectors=study.entries.get("sectors"))
        effective, notes = (
            (base, []) if plan is None else validate_plan(plan, tables, base)
        )
    overrides, unparsed = parse_overrides(study.entries.get("assumptions"))
    details, unmatched = apply_overrides(tables, overrides)
    notes.extend([*unparsed, *unmatched])
    techs, sectors, efficiencies = template_args(effective, tables)
    figure = build_assumptions_figure(
        tables,
        techs,
        capacity_factors(study.workdir, study.cfg, techs),
        efficiencies=efficiencies,
        sectors=sectors,
        details=details,
    )
    payload = json.dumps(figure).encode()
    figure_id = store_figure(
        project, session_id, "assumptions.json", [payload], max_bytes
    )
    numbers = {
        str(horizon): {
            tech: technology_numbers(table, tech)
            for tech in techs
            if tech in table.index
        }
        for horizon, table in tables.items()
    }
    groups = [group.label for group in effective.groups]
    return {
        "figure_id": figure_id,
        "name": FIGURE_NAME,
        "caption": _caption(techs, groups, study.horizons, study.source),
        "media_type": "application/json",
        "source": study.source,
        "horizons": study.horizons,
        "technologies": techs,
        "numbers": numbers,
        "plan": effective.model_dump(),
        "notes": notes,
    }


def show_assumptions_catalogue(
    project: Project,
    session_id: uuid.UUID,
    *,
    horizons: list[int] | None,
    fetch: Callable[[str], bytes] | None = None,
) -> dict[str, Any]:
    """The rows the cost data holds for the horizons and the default plan:
    what a planner chooses from."""
    study = _load_study(project, session_id, horizons, fetch)
    plan = default_plan(study.cfg, study.tables, sectors=study.entries.get("sectors"))
    return {
        "horizons": study.horizons,
        "source": study.source,
        "default_plan": plan.model_dump(),
        "catalogue": catalogue_rows(study.tables),
    }
