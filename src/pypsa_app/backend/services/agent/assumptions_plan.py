"""What the assumptions chart shows for a study: the plan and its defaults.

The chart's inputs beyond the cost tables (which rows, their sector blocks,
which efficiencies are coefficients of performance, which side products to
draw) are a plan. The default plan is deterministic: the electricity config's
carriers, extended by curated rows for every sector the specs settles,
grouped and kinded by static tables, side products read off the raw rows.
A planner may post a refinement, which `validate_plan` checks against the
tables before anything is drawn, so the template never sees an id the cost
data lacks. Pure: tables and config in, a plan out.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.referee.specs import SECTORS, is_all
from pypsa_app.backend.schemas.agent import (
    MAX_CHART_TECHNOLOGIES,
    MAX_PLAN_TECHNOLOGIES,
    AgentAssumptionsGroup,
    AgentAssumptionsPlan,
    EfficiencyKindName,
)
from pypsa_app.backend.services.agent import figure_templates

if TYPE_CHECKING:
    import pandas as pd

# The raw parameters the figure and the numbers carry; the preparation adds
# a `has_<attr>` flag per parameter saying whether the data provided it.
RAW_ATTRS = ("investment", "lifetime", "FOM", "VOM", "efficiency", "fuel")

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

# The rows a coupled sector adds to the chart, in the cost table's names:
# few per sector, the ones a sign-off turns on. A sector absent here adds
# nothing (its costs are not what the study will argue about).
_TRANSPORT_FUELS = ["electrolysis", "Fischer-Tropsch", "methanolisation"]
SECTOR_TECHNOLOGIES: dict[str, list[str]] = {
    "heating": [
        "central air-sourced heat pump",
        "decentral air-sourced heat pump",
        "decentral ground-sourced heat pump",
        "central resistive heater",
        "decentral gas boiler",
        "central water tank storage",
        "central geothermal heat source",
        "central water pit storage",
    ],
    "transport": _TRANSPORT_FUELS,
    "aviation": _TRANSPORT_FUELS,
    "biomass": [
        "BtL",
        "biogas",
        "solid biomass",
        "electrobiofuels",
        "biomass-to-methanol",
        "BioSNG",
    ],
    # The hydrogen grid, the DRI route and carbon management ride the
    # industry toggle: that is the sector whose demand they serve.
    "industry": [
        "electrolysis",
        "hydrogen storage underground",
        "H2 (g) pipeline",
        "H2 (g) pipeline repurposed",
        "hydrogen direct iron reduction furnace",
        "direct air capture",
        "CO2 pipeline",
        # the endogenous steel and cement routes of the fork
        "blast furnace-basic oxygen furnace",
        "electric arc furnace",
        "cement dry clinker",
        "cement carbon capture retrofit",
    ],
    "shipping": [*_TRANSPORT_FUELS, "CH4 liquefaction"],
}

# The sector block a row sits in; an unlisted row is power.
POWER = "Power"
SECTOR_OF: dict[str, str] = {
    **dict.fromkeys(SECTOR_TECHNOLOGIES["heating"], "Heat"),
    **dict.fromkeys(
        (
            "electrolysis",
            "fuel cell",
            "hydrogen storage underground",
            "hydrogen storage tank type 1",
            "H2 (g) pipeline",
            "H2 (g) pipeline repurposed",
            "hydrogen direct iron reduction furnace",
        ),
        "Hydrogen",
    ),
    **dict.fromkeys(
        ("direct air capture", "CO2 pipeline", "cement carbon capture retrofit"),
        "Carbon",
    ),
    **dict.fromkeys(
        (
            "blast furnace-basic oxygen furnace",
            "electric arc furnace",
            "cement dry clinker",
        ),
        "Industry",
    ),
    **dict.fromkeys(
        (
            "Fischer-Tropsch",
            "methanolisation",
            "BtL",
            "biogas",
            "solid biomass",
            "electrobiofuels",
            "biomass-to-methanol",
            "BioSNG",
            "CH4 liquefaction",
        ),
        "Fuels",
    ),
}

# The `efficiency-<product>` parameters a row may carry that are outputs
# per unit of input (the rest, e.g. `efficiency-biomass`, are inputs).
SIDE_PRODUCTS = ("electricity", "heat")
_OTHER = "Other"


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


def efficiency_kind(tech: str) -> EfficiencyKindName:
    """How a row's efficiency reads: heat pumps carry a coefficient of
    performance; round trips are derived from a storage's ends elsewhere."""
    return "cop" if "heat pump" in tech else "efficiency"


def known_rows(tables: dict[int, pd.DataFrame]) -> list[str]:
    """Every row id the tables hold, in first-seen order."""
    known: list[str] = []
    for table in tables.values():
        known.extend(str(t) for t in table.index if str(t) not in known)
    return known


def _positive_cell(table: pd.DataFrame, tech: str, column: str) -> float | None:
    if tech not in table.index or column not in table.columns:
        return None
    try:
        value = float(table.loc[tech, column])
    except (TypeError, ValueError):
        return None
    return None if math.isnan(value) or value <= 0 else value


def side_product_options(tables: dict[int, pd.DataFrame], tech: str) -> list[str]:
    """The side products the raw rows carry for a technology, in any horizon."""
    return [
        product
        for product in SIDE_PRODUCTS
        if any(
            _positive_cell(table, tech, f"efficiency-{product}") is not None
            for table in tables.values()
        )
    ]


def _plan_over(
    techs: list[str], tables: dict[int, pd.DataFrame]
) -> AgentAssumptionsPlan:
    """Group, kind and side-product a technology list by the static tables."""
    by_label: dict[str, list[str]] = {}
    for tech in techs[:MAX_CHART_TECHNOLOGIES]:
        by_label.setdefault(SECTOR_OF.get(tech, POWER), []).append(tech)
    groups = [
        AgentAssumptionsGroup(label=label, technologies=members)
        for label, members in by_label.items()
    ]
    ordered = [tech for group in groups for tech in group.technologies]
    return AgentAssumptionsPlan(
        technologies=ordered,
        groups=groups,
        efficiency_kinds={
            tech: efficiency_kind(tech)
            for tech in ordered
            if efficiency_kind(tech) != "efficiency"
        },
        side_products={
            tech: products
            for tech in ordered
            if (products := side_product_options(tables, tech))
        },
    )


def _settled_sectors(sectors: Any) -> list[str]:
    if is_all(sectors):
        return list(SECTORS)
    if isinstance(sectors, list):
        return [str(s) for s in sectors]
    return []


def default_plan(
    cfg: dict[str, Any], tables: dict[int, pd.DataFrame], *, sectors: Any = None
) -> AgentAssumptionsPlan:
    """The plan without a planner: the electricity config's rows plus the
    curated rows of every settled sector, as far as the tables hold them."""
    known = set(known_rows(tables))
    techs = [tech for tech in default_technologies(cfg) if tech in known]
    for sector in _settled_sectors(sectors):
        techs.extend(
            tech
            for tech in SECTOR_TECHNOLOGIES.get(sector, [])
            if tech in known and tech not in techs
        )
    return _plan_over(techs, tables)


def explicit_plan(
    technologies: list[str], tables: dict[int, pd.DataFrame]
) -> AgentAssumptionsPlan:
    """The plan over rows the consultant named: grouped and kinded, nothing added."""
    return _plan_over(list(dict.fromkeys(technologies)), tables)


def catalogue_rows(tables: dict[int, pd.DataFrame]) -> list[dict[str, Any]]:
    """Every row a plan may name, with what the data provides for it."""
    rows: list[dict[str, Any]] = []
    for tech in known_rows(tables):
        holding = [table for table in tables.values() if tech in table.index]
        first = holding[0].loc[tech]
        rows.append(
            {
                "id": tech,
                "investment_unit": str(first.get("investment_unit") or ""),
                "provides": [
                    attr
                    for attr in RAW_ATTRS
                    if any(bool(t.loc[tech].get(f"has_{attr}", False)) for t in holding)
                ],
                "side_products": side_product_options(tables, tech),
                "source": str(first.get("source") or ""),
            }
        )
    return rows


def validate_plan(
    plan: AgentAssumptionsPlan,
    tables: dict[int, pd.DataFrame],
    default: AgentAssumptionsPlan,
) -> tuple[AgentAssumptionsPlan, list[str]]:
    """A posted plan against the tables: what can be drawn, and what went.

    Unknown rows are dropped, the list is capped, the groups are made a
    partition of what is kept (rows in no group form a trailing block), and
    kinds and side products are kept only for kept rows the data supports.
    A plan that keeps nothing yields the default.
    """
    notes: list[str] = []
    known = set(known_rows(tables))
    unknown = [t for t in dict.fromkeys(plan.technologies) if t not in known]
    if unknown:
        notes.append("Dropped technologies the cost data lacks: " + ", ".join(unknown))
    kept = [t for t in dict.fromkeys(plan.technologies) if t in known]
    if len(kept) > MAX_PLAN_TECHNOLOGIES:
        notes.append(
            f"Kept the first {MAX_PLAN_TECHNOLOGIES} of {len(kept)} technologies"
        )
        kept = kept[:MAX_PLAN_TECHNOLOGIES]
    if not kept:
        notes.append(
            "The plan named no technology the cost data holds; drew the default"
        )
        return default, notes
    grouped: set[str] = set()
    groups: list[AgentAssumptionsGroup] = []
    for group in plan.groups:
        members = [t for t in group.technologies if t in kept and t not in grouped]
        if not members:
            continue
        grouped.update(members)
        groups.append(AgentAssumptionsGroup(label=group.label, technologies=members))
    rest = [t for t in kept if t not in grouped]
    if rest:
        groups.append(AgentAssumptionsGroup(label=_OTHER, technologies=rest))
    ordered = [tech for group in groups for tech in group.technologies]
    side_products: dict[str, list[str]] = {}
    for tech, products in plan.side_products.items():
        if tech not in ordered:
            continue
        allowed = side_product_options(tables, tech)
        wanted = [p for p in products if p in allowed]
        missing = [p for p in products if p not in allowed]
        if missing:
            notes.append(
                f"Dropped side products the data lacks for {tech}: "
                + ", ".join(missing)
            )
        if wanted:
            side_products[tech] = wanted
    return (
        AgentAssumptionsPlan(
            technologies=ordered,
            groups=groups,
            efficiency_kinds={
                t: k for t, k in plan.efficiency_kinds.items() if t in ordered
            },
            side_products=side_products,
            plain_summary=plan.plain_summary,
        ),
        notes,
    )


def _efficiency_value(tables: dict[int, pd.DataFrame], tech: str) -> float:
    """The last horizon's provided efficiency, else 1 (a pass-through)."""
    for table in reversed(list(tables.values())):
        if tech in table.index and bool(table.loc[tech].get("has_efficiency", False)):
            value = _positive_cell(table, tech, "efficiency")
            if value is not None:
                return value
    return 1.0


def template_args(
    plan: AgentAssumptionsPlan, tables: dict[int, pd.DataFrame]
) -> tuple[list[str], dict[str, str], dict[str, figure_templates.Efficiency]]:
    """The template's technology list, sector map and given efficiencies."""
    sectors = {
        tech: group.label for group in plan.groups for tech in group.technologies
    }
    efficiencies: dict[str, figure_templates.Efficiency] = {}
    for tech in plan.technologies:
        kind = plan.efficiency_kinds.get(tech, "efficiency")
        products = plan.side_products.get(tech, [])
        if kind == "efficiency" and not products:
            continue
        values: dict[str, float] = {}
        for product in products:
            for table in reversed(list(tables.values())):
                value = _positive_cell(table, tech, f"efficiency-{product}")
                if value is not None:
                    values[product] = value
                    break
        efficiencies[tech] = figure_templates.Efficiency(
            value=_efficiency_value(tables, tech), kind=kind, side_products=values
        )
    return list(plan.technologies), sectors, efficiencies
