"""Typed facts about what a record is made of, for the chart catalogue."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

import pandas as pd

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from recordstats.reader import RecordReader

# A bus unit in tonnes (`t`, `t_co2`, `Mt`): mass, not energy.
_TONNE_UNIT = re.compile(r"[kMG]?t(?:$|[_\W])", re.IGNORECASE)
# Branches carry flow between buses and own no energy carrier of their own.
_PASSIVE = frozenset({"Line", "Transformer"})
# A cap at or above this is no limit in practice.
_UNBOUNDED = 1e12
_LIMIT_SENSES = frozenset({"<=", "=="})


def is_mass_unit(unit: str | None) -> bool:
    """Whether `unit` is a tonne unit (`t_co2`, `kt`, `Mt`), so mass and not energy."""
    return isinstance(unit, str) and _TONNE_UNIT.match(unit.strip()) is not None


@dataclass(frozen=True)
class BusCarrierSummary:
    """One bus carrier: its unit, buses, the asset carriers on it and its load.

    `carriers` are the sorted carriers of the assets with a port on one of its
    buses. `load` is the Load withdrawal over the horizon, weighted by the
    objective snapshot weighting: results `p` when solved, `p_set` otherwise.
    """

    name: str
    unit: str | None
    mass: bool
    bus_count: int
    carriers: tuple[str, ...]
    load: float


@dataclass(frozen=True)
class SnapshotSummary:
    """The snapshot axis: count, span, inferred step, horizon and weighted hours.

    `step` is the median timestamp spacing within the first period; `horizon` is
    that period's end minus start plus the step. `start`, `end`, `step` and
    `horizon` are None off a timestamp axis.
    """

    count: int
    start: datetime | None
    end: datetime | None
    step: timedelta | None
    weighted_hours: float
    horizon: timedelta | None = None


def atmosphere_carrier(bus_carriers: Sequence[BusCarrierSummary]) -> str | None:
    """The mass carrier named `co2` that stands for the atmosphere, if any.

    Among mass carriers whose name contains `co2` (any case): the exact name
    `co2`, else one containing `atmosphere`, else the shortest (alphabetical on ties).
    """
    names = sorted(b.name for b in bus_carriers if b.mass and "co2" in b.name.lower())
    if not names:
        return None
    if "co2" in names:
        return "co2"
    named = [n for n in names if "atmosphere" in n.lower()]
    return min(named or names, key=lambda n: (len(n), n))


def _has_column(reader: RecordReader, component: str, column: str) -> bool:
    return component in reader.components and column in reader.static_columns(component)


def _bus_table(reader: RecordReader) -> pd.DataFrame:
    """`name, carrier, unit` of every bus, a missing column as None."""
    if "Bus" not in reader.components:
        return pd.DataFrame({"name": [], "carrier": [], "unit": []})
    columns = [c for c in ("carrier", "unit") if _has_column(reader, "Bus", c)]
    frame = reader.static("Bus", columns)
    for column in ("carrier", "unit"):
        if column not in frame.columns:
            frame[column] = None
    return frame[["name", "carrier", "unit"]].astype(object)


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _asset_ports(reader: RecordReader, component: str) -> pd.DataFrame:
    """`name, carrier, bus` of every port of `component`'s members."""
    if component not in reader.connected or not _has_column(
        reader, component, "carrier"
    ):
        return pd.DataFrame({"name": [], "carrier": [], "bus": []})
    members = reader.static(component, ["carrier"])
    ports = reader.connections(component)[["name", "bus"]]
    return ports.merge(members, on="name")[["name", "carrier", "bus"]]


def _asset_components(reader: RecordReader) -> list[str]:
    return sorted(
        c for c in reader.connected if c not in _PASSIVE and c in reader.components
    )


def _loads(reader: RecordReader) -> pd.DataFrame:
    """`bus, load` per Load: the objective-weighted withdrawal over the horizon."""
    if "Load" not in reader.components or "Load" not in reader.connected:
        return pd.DataFrame({"bus": [], "load": []})
    solved = reader.has_results and "p" in reader.outputs
    view = reader.output_view("p") if solved else reader.attribute_view("p_set")
    static_p_set = not solved and _has_column(reader, "Load", "p_set")
    default = "COALESCE(m.p_set, 0.0)" if static_p_set else "0.0"
    static = reader.static_view("Load")
    sql = f"""
        WITH m AS (SELECT name, {"p_set" if static_p_set else "NULL"} AS p_set
                   FROM {static}),
        v AS (SELECT name, snapshot, period, AVG(value) AS value FROM {view}
              WHERE name IN (SELECT name FROM m) GROUP BY name, snapshot, period),
        w AS (SELECT period, snapshot, objective FROM {reader.snapshot_weightings})
        SELECT m.name AS name, SUM(
            COALESCE(per.value, bc.value, {default})
            * w.objective) AS load
        FROM m CROSS JOIN w
        LEFT JOIN v per ON per.name = m.name AND per.snapshot = w.snapshot
            AND per.period IS NOT DISTINCT FROM w.period
        LEFT JOIN v bc ON bc.name = m.name AND bc.snapshot IS NULL
        GROUP BY m.name
    """  # noqa: S608
    totals = reader.query(sql)
    buses = reader.connections("Load")[["name", "bus"]].drop_duplicates("name")
    merged = buses.merge(totals, on="name")
    return merged.groupby("bus", as_index=False)["load"].sum()


def bus_carrier_summaries(reader: RecordReader) -> tuple[BusCarrierSummary, ...]:
    """One summary per bus carrier, sorted by name."""
    buses = _bus_table(reader).dropna(subset=["carrier"])
    if buses.empty:
        return ()
    carrier_of = dict(zip(buses["name"], buses["carrier"], strict=True))
    used: dict[str, set[str]] = {}
    for component in _asset_components(reader):
        for _, carrier, bus in _asset_ports(reader, component).itertuples(index=False):
            if isinstance(carrier, str) and carrier and bus in carrier_of:
                used.setdefault(carrier_of[bus], set()).add(carrier)
    loads = _loads(reader)
    load_by_bus = dict(zip(loads["bus"], loads["load"], strict=True))
    summaries = []
    for name, group in buses.groupby("carrier", sort=True):
        units = sorted({u for u in map(_text, group["unit"]) if u})
        mass_units = [u for u in units if is_mass_unit(u)]
        unit = (mass_units or units or [""])[0] or None
        load = sum(float(load_by_bus.get(b, 0.0)) for b in group["name"])
        summaries.append(
            BusCarrierSummary(
                name=str(name),
                unit=unit,
                mass=bool(mass_units),
                bus_count=len(group),
                carriers=tuple(sorted(used.get(str(name), ()))),
                load=load,
            )
        )
    return tuple(summaries)


def asset_carriers(
    reader: RecordReader, component: str, *, energy_only: bool = False
) -> tuple[str, ...]:
    """The sorted distinct carriers of `component`'s members.

    With `energy_only`, members whose every port is on a mass bus are left out.
    """
    if not _has_column(reader, component, "carrier"):
        return ()
    if not energy_only:
        members = reader.static(component, ["carrier"])
    else:
        ports = _asset_ports(reader, component)
        buses = _bus_table(reader)
        mass_buses = {
            b
            for b, u in zip(buses["name"], buses["unit"], strict=True)
            if is_mass_unit(_text(u))
        }
        ports["mass"] = ports["bus"].isin(mass_buses)
        mass_only = ports.groupby("name")["mass"].all()
        keep = {n for n, only in mass_only.items() if not only}
        members = reader.static(component, ["carrier"])
        has_ports = set(ports["name"])
        members = members[members["name"].isin(keep) | ~members["name"].isin(has_ports)]
    return tuple(sorted({c for c in members["carrier"] if isinstance(c, str) and c}))


def snapshot_summary(reader: RecordReader) -> SnapshotSummary:
    """The snapshot count, span, step and weighted hours."""
    weights = reader.weightings()
    weighted = float(weights["objective"].sum()) if not weights.empty else 0.0
    count = reader.snapshot_count
    if not reader.snapshot_is_timestamp or weights.empty:
        return SnapshotSummary(count, None, None, None, weighted)
    stamps = pd.DatetimeIndex(weights["snapshot"])
    first = weights["period"].iloc[0]
    in_first = (
        stamps if pd.isna(first) else stamps[(weights["period"] == first).to_numpy()]
    )
    spacing = in_first.sort_values().to_series().diff().dropna()
    step = spacing.median().to_pytimedelta() if len(spacing) else None
    span = (in_first.max() - in_first.min()).to_pytimedelta()
    return SnapshotSummary(
        count=count,
        start=stamps.min().to_pydatetime(),
        end=stamps.max().to_pydatetime(),
        step=step,
        weighted_hours=weighted,
        horizon=span + (step or timedelta(0)),
    )


def component_counts(reader: RecordReader) -> dict[str, int]:
    """The member count of every component the record holds."""
    counts = {}
    for component in sorted(reader.components):
        frame = reader.query(
            f"SELECT COUNT(*) AS n FROM {reader.static_view(component)}"  # noqa: S608
        )
        counts[component] = int(frame["n"].iloc[0])
    return counts


def countries(reader: RecordReader) -> tuple[str, ...]:
    """The sorted distinct bus countries, empty without a `country` column."""
    if not _has_column(reader, "Bus", "country"):
        return ()
    frame = reader.static("Bus", ["country"])
    return tuple(sorted({c for c in frame["country"] if isinstance(c, str) and c}))


def emission_factors(reader: RecordReader) -> dict[str, float]:
    """The non-zero `Carrier.co2_emissions` values by carrier name."""
    if not _has_column(reader, "Carrier", "co2_emissions"):
        return {}
    frame = reader.static("Carrier", ["co2_emissions"])
    return {
        str(name): float(value)
        for name, value in zip(frame["name"], frame["co2_emissions"], strict=True)
        if pd.notna(value) and value != 0 and math.isfinite(float(value))
    }


def co2_limit(reader: RecordReader) -> float | None:
    """The smallest CO2 cap among the `<=` and `==` global constraints, if any.

    Caps at or above 1e12 stand for no limit and are ignored.
    """
    columns = ("carrier_attribute", "sense", "constant")
    if not all(_has_column(reader, "GlobalConstraint", c) for c in columns):
        return None
    frame = reader.static("GlobalConstraint", columns)
    caps = [
        float(constant)
        for attribute, sense, constant in zip(
            frame["carrier_attribute"], frame["sense"], frame["constant"], strict=True
        )
        if attribute == "co2_emissions"
        and sense in _LIMIT_SENSES
        and pd.notna(constant)
        and float(constant) < _UNBOUNDED
    ]
    return min(caps) if caps else None
