"""Measuring one network for a comparison: its statistic as rows of panel,
group and sector, in units it states, read with its own profile.

The `compare` source (`compare.py`) measures every network of a comparison
here and then sets them side by side; the scorecard reads its indicators
through the same `measure`, so a number on the scorecard is the number on
the comparison chart.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pandas as pd

from pypsa_app.backend.kernel.record import record_state
from pypsa_app.backend.schemas.charts import CompareQuery
from pypsa_app.backend.services.charts.aggregate import UNASSIGNED
from pypsa_app.backend.services.charts.currency import priced
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.charts.quantity import format_quantity
from pypsa_app.backend.services.charts.sources.emissions import (
    MASS_UNIT,
    read_emissions,
)
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.statistics.service import (
    MAX_ROWS,
    StatisticsResultTooLargeError,
)
from recordstats.engine import compute_statistics
from recordstats.query import (
    CAPACITY_METRICS,
    COMPONENTS,
    STATIC_METRICS,
    StatisticsQuery,
)
from recordstats.vocabulary import StatisticsFilters

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pypsa_app.backend.services.charts.profile import RecordProfile

__all__ = [
    "CAPITAL",
    "COSTS",
    "FLOWS",
    "INTENSIVE",
    "NOISE",
    "OPERATIONAL",
    "TOTAL_GROUP",
    "Measured",
    "common_energy_unit",
    "measure",
    "period_of",
    "present_bus_carriers",
    "short_name",
]

# Quantities that do not add up over carriers, scenarios' groups or sectors.
INTENSIVE: Final = frozenset({"prices", "capacity_factor", "market_value"})
# Flows: measured on buses, so a flow's panel is its bus carrier's sector.
FLOWS: Final = frozenset(
    {"energy_balance", "supply", "withdrawal", "transmission", "curtailment"}
)
COSTS: Final = frozenset(
    {
        "system_cost",
        "capex",
        "opex",
        "installed_capex",
        "expanded_capex",
        "overnight_cost",
        "fom",
        "revenue",
    }
)
# What a capacity is counted on: every component with a nominal capacity.
_CAPACITY_COMPONENTS: Final = tuple(
    c for c in COMPONENTS if c not in ("Bus", "Load", "ShuntImpedance")
)
# What a metric that reads no results still draws on an unsolved network.
UNSOLVED_OK: Final = frozenset({"installed_capacity", "installed_capex"})
# capex against opex: what `by="cost_type"` splits system cost into.
CAPITAL: Final = "capital costs"
OPERATIONAL: Final = "operational costs"
TOTAL_GROUP: Final = "total"
_EMPTY: Final = pd.DataFrame(
    {"panel": [], "group": [], "sector": [], "value": []}
).astype({"value": float})
# How many measured networks the process keeps: a scorecard of twelve
# networks reads eight indicators each.
_MEASURES_KEPT: Final = 512
# Relative floor under which a value is float noise, not an amount.
NOISE: Final = 1e-9
# An energy unit with its prefix and qualifier (`MWh_th`, `GWh_LHV`).
_ENERGY: Final = re.compile(r"^([kMGTP]?)Wh(_\w+)?$")
_ENERGY_PREFIX: Final = {"": 1.0, "k": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "P": 1e15}
# Carriers that move a carrier between places rather than supply or use it.
TRANSPORT: Final = re.compile(
    r"^(AC|DC)$|pipeline|transmission|interconnector|HVDC|HVAC", re.IGNORECASE
)


@dataclass
class Measured:
    """One network's statistic: `[panel, group, value]` rows, each panel's unit,
    and what was noted reading it."""

    rows: pd.DataFrame
    units: dict[str, str | None]
    notes: list[str] = field(default_factory=list)
    carriers: set[str] = field(default_factory=set)


# Measuring one network.


def measure(params: CompareQuery, record: Path, network: str) -> Measured:
    """One network's statistic as `[panel, group, value]` rows and their units.

    Kept per query, network and record state: a scorecard reads the same
    indicators on every view, and an adjusted comparison re-measures only the
    networks its change touches. Each caller gets its own copy.
    """
    kept = _measured(
        params.model_dump_json(), str(record), record_state(record), network
    )
    return Measured(
        kept.rows.copy(), dict(kept.units), list(kept.notes), set(kept.carriers)
    )


@lru_cache(maxsize=_MEASURES_KEPT)
def _measured(query: str, record: str, _state: str, network: str) -> Measured:
    path = Path(record)
    return _measure(
        CompareQuery.model_validate_json(query), record_profile(path), path, network
    )


def _measure(
    params: CompareQuery, profile: RecordProfile, record: Path, network: str
) -> Measured:
    if not profile.solved and params.metric not in UNSOLVED_OK:
        msg = f"{network}: the network is not solved; {params.metric} reads its results"
        raise ChartRenderError(msg)
    if profile.stochastic:
        msg = (
            f"{network}: the network has several scenarios of its own; "
            "compare one at a time"
        )
        raise ChartRenderError(msg)
    period, notes = period_of(params.period, profile, network)
    present = present_bus_carriers(params.bus_carrier, profile)
    if present is not None and not present:
        # a set compares what each network has: one without the carrier is a zero
        notes.append(f"has no {_listed(params.bus_carrier)}")
        return Measured(_EMPTY.copy(), {"": None}, notes)
    if present is not None:
        params = params.model_copy(update={"bus_carrier": present})
    if params.metric == "emissions":
        return _emissions(params, profile, record, network, period, notes)
    if params.by == "cost_type":
        return _cost_types(params, profile, record, network, period, notes)
    raw, unit = _statistic(params, record, network, period)
    return _placed(params, profile, raw, unit, [record], notes)


def present_bus_carriers(
    wanted: str | list[str] | None, profile: RecordProfile
) -> list[str] | None:
    """The bus carriers of a list filter this network has, in its order; None
    for no filter or a single name (a name may be a pattern the engine reads)."""
    if not isinstance(wanted, list):
        return None
    have = {b.name for b in profile.bus_carriers}
    return [b for b in wanted if b in have]


def _listed(wanted: str | list[str] | None) -> str:
    return ", ".join(wanted) if isinstance(wanted, list) else str(wanted)


def period_of(
    wanted: int | None, profile: RecordProfile, network: str
) -> tuple[int | None, list[str]]:
    """The period to read off a multi-period network: `wanted`, else its last."""
    if not profile.multi_period:
        return None, []
    if wanted is None:
        last = profile.periods[-1]
        periods = ", ".join(str(p) for p in profile.periods)
        return last, [f"its last period {last} compared, of {periods}"]
    if wanted not in profile.periods:
        periods = ", ".join(str(p) for p in profile.periods)
        msg = f"period: {network} has no period {wanted}; it has {periods}"
        raise ChartRenderError(msg)
    return wanted, []


def _query(
    params: CompareQuery,
    metric: str,
    network: str,
    *,
    groupby: list[str],
) -> StatisticsQuery:
    """The statistics query one network is measured with."""
    static = metric in STATIC_METRICS
    intensive = metric in INTENSIVE
    time: str | None = None
    if not static:
        time = None if intensive else "sum"
    components = None if metric == "prices" else params.components
    if components is None and metric in CAPACITY_METRICS and not params.storage:
        # a store's capacity is energy: it never sums with the power of the rest
        components = [c for c in _CAPACITY_COMPONENTS if c != "Store"]
    filters = StatisticsFilters(
        bus_carrier=params.bus_carrier,
        carrier=None if metric == "prices" else params.carrier,
        components=components,
    )
    extra: dict[str, object] = {}
    if params.direction is not None:
        extra["direction"] = params.direction
    if params.storage:
        extra["storage"] = True
    return StatisticsQuery(
        metric=metric,
        networks=[network],
        groupby=groupby,
        groupby_time=time,
        window=None if static else params.window,
        filters=filters,
        **extra,
    )


def _statistic(
    params: CompareQuery,
    record: Path,
    network: str,
    period: int | None,
    *,
    metric: str | None = None,
) -> tuple[pd.DataFrame, str | None]:
    """`[bus_carrier, carrier, value]` of the metric on one network, in `period`."""
    metric = metric or params.metric
    if metric == "prices" and (params.carrier or params.components):
        msg = "prices are per bus: filter by bus_carrier, not carrier or components"
        raise ChartRenderError(msg)
    groupby = ["bus_carrier"] if metric == "prices" else ["bus_carrier", "carrier"]
    query = _query(params, metric, network, groupby=groupby)
    result = compute_statistics(query, [record])
    frame = result.frame
    if len(frame) > MAX_ROWS:
        raise StatisticsResultTooLargeError(len(frame), MAX_ROWS)
    if period is not None and "period" in frame:
        frame = frame[frame["period"].astype(str) == str(period)]
    if "carrier" not in frame:
        frame = frame.assign(carrier=frame["bus_carrier"])
    frame = frame.assign(
        bus_carrier=frame["bus_carrier"].map(_named),
        carrier=frame["carrier"].map(_named),
    )
    return frame[["bus_carrier", "carrier", "value"]], result.unit


def _named(value: object) -> str:
    if pd.isna(value):
        return UNASSIGNED
    return str(value) or UNASSIGNED


def _placed(
    params: CompareQuery,
    profile: RecordProfile,
    raw: pd.DataFrame,
    unit: str | None,
    records: Sequence[Path],
    notes: list[str],
) -> Measured:
    """Rows of `[bus_carrier, carrier, value]` placed into panels and groups."""
    metric = params.metric
    raw = raw[raw["value"].abs() > 0]
    mass = profile.mass_bus_carriers
    carriers = {str(c) for c in raw["carrier"]} | {str(b) for b in raw["bus_carrier"]}
    if metric in CAPACITY_METRICS:
        # a converter's capacity reads at each of its ports, the input side
        # negative: what it can deliver is its output, so the input is left out
        raw = raw[raw["value"] > 0]
    if metric in FLOWS and params.carrier is None:
        # what lines, links and pipelines carry between buses of one carrier
        # is transport, not supply or use: it nets out of a carrier's balance
        raw = raw[~raw["carrier"].map(lambda c: bool(TRANSPORT.search(str(c))))]
    if metric in FLOWS or metric in CAPACITY_METRICS:
        is_mass = raw["bus_carrier"].isin(list(mass))
        if is_mass.any() and not is_mass.all():
            left = sorted({str(b) for b in raw.loc[is_mass, "bus_carrier"]})
            notes.append(
                f"left out, measured in mass rather than energy: {', '.join(left)}"
            )
            raw = raw[~is_mass]
    if metric == "capacity_factor":
        raw = raw.assign(value=raw["value"] * 100.0)
        unit = "%"
    elif metric == "market_value":
        unit = "currency / MWh"
    if metric in COSTS or metric in ("prices", "market_value"):
        unit = priced(unit, records)

    def panel_of(bus_carrier: str, carrier: str) -> str:
        if params.panels is None:
            return ""
        if params.panels == "bus_carrier":
            return bus_carrier
        if metric in FLOWS:
            return profile.bus_sector(bus_carrier)
        return profile.carrier_sector(carrier, bus_carrier)

    def group_of(bus_carrier: str, carrier: str) -> str:
        by = params.by
        if by == "sector":
            return profile.carrier_sector(carrier, bus_carrier)
        if by == "carrier":
            return bus_carrier if metric == "prices" else carrier
        if by == "bus_carrier":
            return bus_carrier
        return TOTAL_GROUP

    if metric in CAPACITY_METRICS and "Carbon" not in (params.sector or ()):
        # capture, storage and venting are rated in tonnes an hour: they never
        # sum with the power of the rest unless the carbon sector is asked for
        carbon = [
            profile.carrier_sector(str(c), str(b)) == "Carbon"
            for b, c in zip(raw["bus_carrier"], raw["carrier"], strict=True)
        ]
        # a mask, not a list: an empty list would select no columns at all
        raw = raw[~pd.Series(carbon, index=raw.index, dtype=bool)]
    rows = pd.DataFrame(
        {
            "panel": [
                panel_of(b, c)
                for b, c in zip(raw["bus_carrier"], raw["carrier"], strict=True)
            ],
            "group": [
                group_of(b, c)
                for b, c in zip(raw["bus_carrier"], raw["carrier"], strict=True)
            ],
            "sector": [
                profile.carrier_sector(c, b)
                for b, c in zip(raw["bus_carrier"], raw["carrier"], strict=True)
            ],
            "bus_carrier": raw["bus_carrier"].astype(str).to_numpy(),
            "value": raw["value"].astype(float).to_numpy(),
        }
    )
    if metric in INTENSIVE:
        # a price or a factor per group is read as it is, never summed
        rows = rows.groupby(["panel", "group", "sector"], sort=False, as_index=False)[
            ["value"]
        ].mean()
        return Measured(rows, _units(rows, unit), notes, carriers)
    units: dict[str, str | None]
    if metric in FLOWS and not unit:
        rows, units = _flow_units(rows, profile, notes)
    else:
        units = _units(rows, unit)
    summed = rows.groupby(["panel", "group", "sector"], sort=False, as_index=False)[
        ["value"]
    ].sum()
    return Measured(summed, units, notes, carriers)


def _units(rows: pd.DataFrame, unit: str | None) -> dict[str, str | None]:
    """`unit` for every panel of `rows`, or for the one unnamed panel."""
    return {str(p): unit for p in rows["panel"].unique()} or {"": unit}


def common_energy_unit(units: set[str]) -> str | None:
    """The one energy unit several qualified ones read as (`MWh` for `MWh` and
    `MWh_el`): None unless every unit is energy with the same prefix."""
    matches = [_ENERGY.match(u) for u in units]
    if len(units) < 2 or not all(matches):  # noqa: PLR2004 a set to reconcile
        return None
    prefixes = {m.group(1) for m in matches if m}
    return f"{prefixes.pop()}Wh" if len(prefixes) == 1 else None


def _flow_units(
    rows: pd.DataFrame, profile: RecordProfile, notes: list[str]
) -> tuple[pd.DataFrame, dict[str, str | None]]:
    """Each panel's energy unit, read off its bus carriers: one shared unit, a
    qualifier dropped when the bases agree (`MWh_th` and `MWh_el` read `MWh`),
    values rescaled to the smallest prefix when the prefixes differ."""
    declared = {b.name: (b.unit or "MWh") for b in profile.bus_carriers}
    units: dict[str, str | None] = {}
    scaled = rows.copy()
    for panel, part in rows.groupby("panel", sort=False):
        names = {declared.get(str(b), "MWh") for b in part["bus_carrier"]}
        if len(names) == 1:
            units[str(panel)] = names.pop()
            continue
        matches = [_ENERGY.match(n) for n in names]
        if not all(matches):
            units[str(panel)] = None
            notes.append(
                f"{panel or 'the flows'}: bus carriers in {', '.join(sorted(names))}"
            )
            continue
        prefixes = {m.group(1) for m in matches if m}
        smallest = min(prefixes, key=lambda p: _ENERGY_PREFIX[p])
        for b in part["bus_carrier"].unique():
            m = _ENERGY.match(declared.get(str(b), "MWh"))
            if m is None:
                continue
            factor = _ENERGY_PREFIX[m.group(1)] / _ENERGY_PREFIX[smallest]
            if factor != 1.0:
                mask = (scaled["panel"] == panel) & (scaled["bus_carrier"] == b)
                scaled.loc[mask, "value"] = scaled.loc[mask, "value"] * factor
        units[str(panel)] = f"{smallest}Wh"
    return scaled, units


def _emissions(
    params: CompareQuery,
    profile: RecordProfile,
    record: Path,
    network: str,
    period: int | None,
    notes: list[str],
) -> Measured:
    """One network's emissions by source, in tonnes, placed into groups."""
    if params.by in ("bus_carrier", "cost_type"):
        msg = f"by: emissions split by sector or carrier, not {params.by}"
        raise ChartRenderError(msg)
    try:
        buckets, unit, read_notes = read_emissions(
            profile, record, network, params.window
        )
    except ChartRenderError as exc:
        # one network that emits nothing is a zero in the comparison, not a refusal
        del exc
        notes.append("emits nothing in the window")
        return Measured(_EMPTY.copy(), {"": MASS_UNIT}, notes)
    notes.extend(read_notes)
    bucket = buckets.get(None if period is None else str(period), {})
    sectors = {c: profile.carrier_sector(c) for c in bucket}
    rows = pd.DataFrame(
        {
            "panel": [sectors[c] if params.panels == "sector" else "" for c in bucket],
            "group": [
                sectors[c]
                if params.by == "sector"
                else TOTAL_GROUP
                if params.by == "none"
                else c
                for c in bucket
            ],
            "sector": [sectors[c] for c in bucket],
            "value": list(bucket.values()),
        }
    )
    total = rows["value"].abs().sum()
    rows = rows[rows["value"].abs() > NOISE * total] if total else rows
    summed = rows.groupby(["panel", "group", "sector"], sort=False, as_index=False)[
        ["value"]
    ].sum()
    units = _units(summed, unit or MASS_UNIT)
    if profile.co2_limit is not None:
        notes.append(f"caps CO2 at {format_quantity(profile.co2_limit, unit)}")
    return Measured(summed, units, notes, set(bucket))


def _cost_types(
    params: CompareQuery,
    profile: RecordProfile,
    record: Path,
    network: str,
    period: int | None,
    notes: list[str],
) -> Measured:
    """System cost split into its capital and operational part."""
    parts: list[pd.DataFrame] = []
    unit: str | None = None
    for metric, name in (("capex", CAPITAL), ("opex", OPERATIONAL)):
        raw, unit = _statistic(params, record, network, period, metric=metric)
        placed = _placed(
            params.model_copy(update={"by": "none", "metric": metric}),
            profile,
            raw,
            unit,
            [record],
            notes,
        )
        parts.append(placed.rows.assign(group=name))
        unit = next(iter(placed.units.values()))
    rows = pd.concat(parts, ignore_index=True)
    summed = rows.groupby(["panel", "group", "sector"], sort=False, as_index=False)[
        ["value"]
    ].sum()
    return Measured(summed, _units(summed, unit), notes)


def short_name(network: str) -> str:
    """A network path as a note names it: the record's folder and file, short."""
    parts = network.removesuffix(".record").split("/")
    return "/".join(parts[-3:]) if len(parts) > 3 else "/".join(parts)  # noqa: PLR2004
