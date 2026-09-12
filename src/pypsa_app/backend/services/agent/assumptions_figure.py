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

Config-declared overrides are the only ones reflected; a value the run
computes from the network (capacity factors, storage `max_hours` bundles)
is out of scope here and is read from a solved run instead.
"""

from __future__ import annotations

import csv
import difflib
import json
import logging
import math
import uuid
from typing import TYPE_CHECKING, Any

import httpx
import pandas as pd

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.referee.tracker import settled_value
from pypsa_app.backend.services.agent.figure_spec import validate_figure
from pypsa_app.backend.services.agent.figures import store_figure
from pypsa_app.backend.services.agent.model_profile import effective_config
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

log = logging.getLogger(__name__)

FIGURE_NAME = "fig-assumptions"
_FETCH_TIMEOUT_S = 60.0
_SOURCE_MAX_CHARS = 160

# The raw parameters the figure and the numbers carry, and the columns that
# come out of the preparation.
_RAW_ATTRS = ("investment", "lifetime", "FOM", "VOM", "efficiency", "fuel")
_PANELS: tuple[tuple[str, str, str], ...] = (
    ("capex_eur_per_kw", "Investment", "EUR/kW (EUR/kWh for storage)"),
    ("efficiency", "Efficiency", "per unit"),
    ("lifetime_years", "Lifetime", "years"),
    ("fuel_eur_per_mwh_th", "Fuel cost", "EUR/MWh thermal"),
)

# Electricity carriers in the config against the technology-data rows that
# price them; a carrier absent here is its own technology name.
TECH_MAP: dict[str, tuple[str, ...]] = {
    "offwind-ac": ("offwind",),
    "offwind-dc": ("offwind",),
    "offwind-float": ("offwind-float",),
    "solar-hsat": ("solar-hsat",),
    "battery": ("battery inverter", "battery storage"),
    "H2": ("electrolysis", "fuel cell", "hydrogen storage underground"),
    "uranium": ("nuclear",),
}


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
    table = table.fillna(fill_values)
    overwrites = dict(costs_cfg.get("overwrites") or {})
    for key in ("capital_cost", "marginal_cost"):
        if costs_cfg.get(key):
            overwrites[key] = costs_cfg[key]
    for attr in ("investment", "lifetime", "FOM", "VOM", "efficiency", "fuel"):
        values = overwrites.get(attr)
        if values:
            series = pd.Series(values, dtype=float)
            idx = series.index.intersection(table.index)
            table.loc[idx, attr] = series.loc[idx]
    factor = _annuity(table["lifetime"], table["discount rate"]) + table["FOM"] / 100.0
    table["capital_cost"] = factor * table["investment"]
    if "gas" in table.index:
        for tech in ("OCGT", "CCGT"):
            if tech in table.index:
                table.loc[tech, "fuel"] = table.loc["gas", "fuel"]
    table["marginal_cost"] = table["VOM"] + table["fuel"] / table["efficiency"]
    if "solar" in table.index and "solar-utility" in table.index:
        table.loc["solar", "capital_cost"] = table.loc["solar-utility", "capital_cost"]
    table = table.rename(index={"solar-utility single-axis tracking": "solar-hsat"})
    for attr in ("capital_cost", "marginal_cost"):
        values = overwrites.get(attr)
        if values:
            series = pd.Series(values, dtype=float)
            idx = series.index.intersection(table.index)
            table.loc[idx, attr] = series.loc[idx]
    table["investment_unit"] = investment_rows["investment_unit"].reindex(table.index)
    table["source"] = (
        investment_rows.get("source", pd.Series(dtype=str))
        .reindex(table.index)
        .fillna("")
        .astype(str)
        .str.slice(0, _SOURCE_MAX_CHARS)
    )
    return table


def default_technologies(cfg: dict[str, Any]) -> list[str]:
    """The technologies the electricity config builds, in costs-table names."""
    electricity = cfg.get("electricity") or {}
    carriers: list[str] = []
    for key in ("renewable_carriers", "conventional_carriers"):
        carriers.extend(electricity.get(key) or [])
    extendable = electricity.get("extendable_carriers") or {}
    for component in ("Generator", "StorageUnit", "Store", "Link"):
        carriers.extend(extendable.get(component) or [])
    out: list[str] = []
    for carrier in carriers:
        for tech in TECH_MAP.get(str(carrier), (str(carrier),)):
            if tech not in out:
                out.append(tech)
    return out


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


def build_assumptions_figure(
    tables: dict[int, pd.DataFrame], technologies: list[str]
) -> dict[str, Any]:
    """A figure.json: four panels (capex, efficiency, lifetime, fuel), one bar
    series per horizon per panel over a shared technology axis, one dataset
    per horizon. Validated before it is returned.
    """
    columns = ["technology", *(key for key, _title, _unit in _PANELS), "source"]
    datasets: dict[str, Any] = {}
    for horizon, table in tables.items():
        rows = []
        for tech in technologies:
            numbers = technology_numbers(table, tech) if tech in table.index else {}
            rows.append(
                [
                    tech,
                    *(numbers.get(key) for key, _t, _u in _PANELS),
                    numbers.get("source", ""),
                ]
            )
        datasets[f"h{horizon}"] = {"columns": columns, "rows": rows}
    grids: list[dict[str, Any]] = []
    x_axes: list[dict[str, Any]] = []
    y_axes: list[dict[str, Any]] = []
    titles: list[dict[str, Any]] = []
    series: list[dict[str, Any]] = []
    positions = (("6%", "56%"), ("56%", "6%"), ("6%", "56%"), ("56%", "6%"))
    for index, (key, title, unit) in enumerate(_PANELS):
        left, right = positions[index]
        top_row = index < 2  # noqa: PLR2004 two rows of two panels
        grids.append(
            {
                "left": left,
                "right": right,
                "top": "8%" if top_row else "56%",
                "bottom": "56%" if top_row else "8%",
            }
        )
        x_axes.append(
            {"type": "category", "gridIndex": index, "axisLabel": {"rotate": 30}}
        )
        y_axes.append({"type": "value", "gridIndex": index, "name": unit})
        titles.append(
            {
                "text": title,
                "left": left,
                "top": "0%" if top_row else "50%",
                "textStyle": {"fontSize": 13},
            }
        )
        series.extend(
            {
                "type": "bar",
                "name": str(horizon),
                "datasetId": f"h{horizon}",
                "xAxisIndex": index,
                "yAxisIndex": index,
                "encode": {"x": "technology", "y": key},
            }
            for horizon in tables
        )
    option = {
        "title": titles,
        "grid": grids,
        "xAxis": x_axes,
        "yAxis": y_axes,
        "dataset": [{"id": ds_id} for ds_id in datasets],
        "legend": {"data": [str(h) for h in tables], "bottom": "0%"},
        "tooltip": {"trigger": "axis"},
        "series": series,
    }
    figure = {"version": 1, "option": option, "datasets": datasets}
    validate_figure(json.dumps(figure).encode(), max_bytes=8 * 1024 * 1024)
    return figure


def _caption(technologies: list[str], horizons: list[int], source: str) -> str:
    years = ", ".join(str(h) for h in horizons)
    return (
        f"Techno-economic assumptions the run will use for {years}: investment, "
        f"efficiency, lifetime and fuel cost per technology, from {source} with "
        f"the workflow's cost config applied ({len(technologies)} technologies)."
    )


# ── the service ───────────────────────────────────────────────────────────


def _study_horizons(
    project: Project, session_id: uuid.UUID, cfg: dict[str, Any]
) -> list[int]:
    """The tracker's settled planning_horizons, else the config's."""
    tracker = session_dir(project, session_id) / "tracker.yaml"
    settled = None
    if tracker.is_file():
        settled = settled_value(tracker.read_text(), "planning_horizons")
    horizons = settled if isinstance(settled, list) else cfg.get("planning_horizons")
    if isinstance(horizons, int):
        horizons = [horizons]
    return [int(h) for h in horizons or []] or [2050]


def _resolve_technologies(
    tables: dict[int, pd.DataFrame], wanted: list[str] | None, cfg: dict[str, Any]
) -> list[str]:
    known: list[str] = []
    for table in tables.values():
        known.extend(str(t) for t in table.index if str(t) not in known)
    if wanted is None:
        return [tech for tech in default_technologies(cfg) if tech in known]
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
    max_bytes: int,
    fetch: Callable[[str], bytes] | None = None,
) -> dict[str, Any]:
    """Draw and store the assumptions figure for a session; the tool's result.

    Returns the stored figure's reference (the keys a `figure` event carries)
    plus the source, the horizons, the technologies and the numbers per
    horizon and technology, so the consultant speaks numbers, not a picture.
    """
    if not has_workflow_clone(project):
        msg = "The project has no workflow checkout yet; create the workspace first"
        raise AssumptionsError(msg)
    workdir = project_dir(project)
    cfg = effective_config(workdir, "")
    entry = dataset_entry(workdir, cfg)
    years = horizons or _study_horizons(project, session_id, cfg)
    cache_dir = ensure_app_dir(project) / "cache"
    tables: dict[int, pd.DataFrame] = {}
    for horizon in years:
        path = locate_costs_csv(
            workdir, cache_dir, entry, cost_year(cfg, horizon), fetch=fetch
        )
        raw = pd.read_csv(path)
        tables[horizon] = prepare_costs_table(raw, cfg.get("costs") or {})
    techs = _resolve_technologies(tables, technologies, cfg)
    source = f"technology-data {entry['version']} ({entry['source']})"
    figure = build_assumptions_figure(tables, techs)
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
    return {
        "figure_id": figure_id,
        "name": FIGURE_NAME,
        "caption": _caption(techs, years, source),
        "media_type": "application/json",
        "source": source,
        "horizons": years,
        "technologies": techs,
        "numbers": numbers,
    }
