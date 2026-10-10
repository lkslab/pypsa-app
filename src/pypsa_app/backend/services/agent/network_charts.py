"""Chart payloads for the app's standard network figures, read off a record.

The network analyst (`agent.network_analyst`) never scripts pypsa: it names
a kind, the app computes the numbers here and lays the chart out through the
figure template of that kind (`figure_templates`), so no multi-thousand-number
payload passes through the model. Each builder returns the template's `data`
plus a small `summary` the analyst quotes from and `notes` on what was
folded or dropped. Everything is read off the record through
`kernel.record`'s SQL door and the map services rather than a rebuilt
pypsa network: a chart needs one aggregate per carrier, which DuckDB
computes over the record's output frames without materialising every
per-snapshot table the way `build_network` does. The sign conventions
mirror `n.statistics.energy_balance`: supply positive, a load negative, a
link port `-p_i`. Units are GW, TWh and bn EUR, rounded; a chart
that cannot be drawn raises `ChartDataError`, client-facing text.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

import pandas as pd

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.record_views import (
    RESULT_OUTPUTS,
    RecordSQL,
    connection_table,
    record_sql,
    static_table,
)
from pypsa_app.backend.services.agent.figure_templates import kept_areas
from pypsa_app.backend.services.figures.spec import MAX_SERIES
from pypsa_app.backend.services.map.metrics import network_map_metrics
from pypsa_app.backend.services.statistics.costs import HOURS_PER_YEAR
from pypsa_app.backend.services.statistics.geo import (
    UnknownBusCarrierError,
    resolve_bus_carrier,
    resolve_bus_locations,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

Quantity = Literal["installed", "optimal"]

# The electricity bus carriers pypsa-eur spreads a power system over; the
# charts fold them into one node.
ELECTRICITY_CARRIERS = frozenset({"AC", "DC", "low voltage"})
ELECTRICITY = "electricity"

MAX_BAR_CARRIERS = 20
MAX_DISPATCH_SNAPSHOTS = 4000
# A flow under this share of a bus carrier's supply folds into "other".
MIN_FLOW_SHARE = 0.005
TOP_N = 8
# Past this many nodes a whole-network sankey is a wall; the note says so.
_MANY_FLOW_NODES = 40

_GW = 1e3
_TWH = 1e6
_BN = 1e9
# Below this a value is numerical noise.
_EPS = 1e-6
_EFFICIENCY_ATTRIBUTES = ("efficiency", "efficiency2", "efficiency3", "efficiency4")


class ChartDataError(DomainError):
    """The chart cannot be drawn from this network; says why."""

    status_code = 422


@dataclass(frozen=True)
class ChartPayload:
    data: dict[str, Any]
    summary: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


# ── helpers ───────────────────────────────────────────────────────────────

_SECTOR_EXACT: dict[str, str] = {
    "ac": "Power",
    "dc": "Power",
    "low voltage": "Power",
    "electricity": "Power",
}
_SECTOR_RULES: list[tuple[tuple[str, ...], str]] = [
    # the steel and cement routes' emission buses are CO2 in tonnes
    (("co2", "process emissions", "emission"), "Carbon"),
    (("h2", "hydrogen"), "Hydrogen"),
    # industrial process heat goes before the Heat rule: the fork's temperature
    # band buses, low-temperature heat for industry and the cement kiln's heat
    # bus are industry demand, not the buildings heat sector
    (("heat100-200 industry", "heat200-500 industry", "heat500+ industry"), "Industry"),
    (("heat for industry", "cement heat"), "Industry"),
    (("heat", "water tank", "water pits"), "Heat"),
    (
        ("ev", "li ion", "land transport", "shipping", "aviation", "kerosene"),
        "Transport",
    ),
    (
        (
            "industry",
            "steel",
            "hbi",
            "dri",
            "cement",
            "clinker",
            "hvc",
            "ammonia",
            "naphtha",
            "methanol",
        ),
        "Industry",
    ),
    (
        (
            "gas",
            "lng",
            "oil",
            "biomass",
            "coal",
            "lignite",
            "uranium",
            "solid",
            "waste",
        ),
        "Fuels",
    ),
    (("battery",), "Power"),
]


def sector_of(bus_carrier: str) -> str | None:
    """The sector a bus carrier belongs to by its name, None when unsure."""
    name = bus_carrier.lower().strip()
    if name in _SECTOR_EXACT:
        return _SECTOR_EXACT[name]
    for needles, sector in _SECTOR_RULES:
        if any(needle in name for needle in needles):
            return sector
    return None


def _round(value: float, digits: int = 3) -> float:
    return round(float(value), digits)


def _is_name(value: object) -> bool:
    return isinstance(value, str) and value not in {"", "-"}


def _fold_electricity(bus_carrier: str) -> str:
    return ELECTRICITY if bus_carrier in ELECTRICITY_CARRIERS else bus_carrier


def _bus_carriers(record_path: Path) -> tuple[pd.DataFrame, list[str]]:
    buses = static_table(record_path, "Bus")
    if buses is None or buses.empty or "carrier" not in buses.columns:
        msg = "the network has no buses to chart"
        raise ChartDataError(msg)
    names = sorted(c for c in buses["carrier"].dropna().unique() if _is_name(c))
    if not names:
        msg = "the network's buses carry no carrier"
        raise ChartDataError(msg)
    return buses, names


def _resolve(record_path: Path, bus_carrier: str | None) -> str:
    _, names = _bus_carriers(record_path)
    return resolve_bus_carrier(names, bus_carrier)


def _electricity_group(record_path: Path, bus_carrier: str | None) -> list[str]:
    """The bus carriers a power chart reads: the electricity fold, or the one named."""
    _, names = _bus_carriers(record_path)
    resolved = resolve_bus_carrier(names, bus_carrier)
    if resolved in ELECTRICITY_CARRIERS:
        return [c for c in names if c in ELECTRICITY_CARRIERS]
    return [resolved]


def _by_level(series: pd.Series, level: str) -> pd.Series:
    """`series` summed onto one index level, or as-is for a flat index."""
    if isinstance(series.index, pd.MultiIndex):
        if level not in series.index.names:
            msg = f"statistic carries no {level} level"
            raise ChartDataError(msg)
        return series.groupby(level=level).sum()
    return series


def _top(values: dict[str, float], n: int = TOP_N) -> dict[str, float]:
    ordered = sorted(values.items(), key=lambda kv: -abs(kv[1]))
    return dict(ordered[:n])


# ── conversion graph ──────────────────────────────────────────────────────


def _attached_carriers(
    record_path: Path, component: str, carrier_of_bus: dict[str, str]
) -> dict[str, str]:
    """Each carrier of a one-port component and the bus carrier most of it sits on."""
    conns = connection_table(record_path, component)
    statics = static_table(record_path, component)
    if conns is None or statics is None or "carrier" not in statics.columns:
        return {}
    merged = conns[conns["role"] == "attached"].merge(
        statics[["name", "carrier"]], on="name", how="left"
    )
    merged["bus_carrier"] = merged["bus"].map(carrier_of_bus)
    merged = merged[
        merged["carrier"].map(_is_name) & merged["bus_carrier"].map(_is_name)
    ]
    out: dict[str, str] = {}
    for carrier, group in merged.groupby("carrier"):
        out[str(carrier)] = str(group["bus_carrier"].mode().iloc[0])
    return out


def _negative_efficiencies(record_path: Path) -> set[tuple[str, str]]:
    """`(link name, bus)` ports whose static efficiency is negative: inputs."""
    with record_sql(record_path) as sql:
        if "Link" not in sql.components:
            return set()
        found: set[tuple[str, str]] = set()
        # pypsa names a link's per-port efficiencies efficiency, efficiency2,
        # ...; the record's long view keys each by the port's bus, and an
        # absent attribute reads as zero rows.
        for attribute in _EFFICIENCY_ATTRIBUTES:
            view = sql.attribute(attribute)
            # Our own `input_<attribute>` view name, never request input.
            query = f"SELECT name, bus, value FROM {view} WHERE snapshot IS NULL"  # noqa: S608
            frame = sql.query(query)
            negative = frame[frame["value"] < 0]
            found |= set(zip(negative["name"], negative["bus"], strict=True))
        return found


def conversion_graph_data(record_path: Path) -> ChartPayload:
    """What converts into what, one node per component carrier."""
    buses, bus_names = _bus_carriers(record_path)
    carrier_of_bus = {
        str(name): str(carrier)
        for name, carrier in zip(buses["name"], buses["carrier"], strict=True)
        if _is_name(carrier)
    }
    generators = _attached_carriers(record_path, "Generator", carrier_of_bus)
    storage = _attached_carriers(record_path, "Store", carrier_of_bus)
    notes: list[str] = []
    for carrier, bus in _attached_carriers(
        record_path, "StorageUnit", carrier_of_bus
    ).items():
        if carrier in storage:
            notes.append(f"{carrier} is both a store and a storage unit; drawn once")
            continue
        storage[carrier] = bus

    links: list[dict[str, Any]] = []
    conns = connection_table(record_path, "Link")
    statics = static_table(record_path, "Link")
    if conns is not None and statics is not None and "carrier" in statics.columns:
        negative = _negative_efficiencies(record_path)
        merged = conns.merge(statics[["name", "carrier"]], on="name", how="left")
        merged["bus_carrier"] = merged["bus"].map(carrier_of_bus)
        merged = merged[
            merged["carrier"].map(_is_name) & merged["bus_carrier"].map(_is_name)
        ]
        inputs: dict[str, set[str]] = {}
        outputs: dict[str, set[str]] = {}
        for row in merged.itertuples(index=False):
            is_input = row.role == "input" or (str(row.name), str(row.bus)) in negative
            side = inputs if is_input else outputs
            side.setdefault(str(row.carrier), set()).add(str(row.bus_carrier))
        skipped: list[str] = []
        for carrier in sorted(set(inputs) | set(outputs)):
            ins = inputs.get(carrier, set())
            outs = outputs.get(carrier, set())
            if len(ins | outs) < 2 or not ins or not outs:  # noqa: PLR2004 one bus carrier: transmission
                skipped.append(carrier)
                continue
            links.append(
                {"name": carrier, "inputs": sorted(ins), "outputs": sorted(outs)}
            )
        if skipped:
            notes.append(
                "transmission links between one bus carrier left out: "
                + ", ".join(skipped)
            )
    if not generators and not storage and not links:
        msg = "the network holds no generators, storage or converting links"
        raise ChartDataError(msg)

    sectors = {name: sector for name in bus_names if (sector := sector_of(name))}
    data = {
        "buses": bus_names,
        "generators": [{"name": c, "bus": b} for c, b in sorted(generators.items())],
        "storage": [{"name": c, "bus": b} for c, b in sorted(storage.items())],
        "links": links,
        "sectors": sectors,
    }
    summary = {
        "bus_carriers": bus_names,
        "generator_carriers": sorted(generators),
        "storage_carriers": sorted(storage),
        "link_carriers": [link["name"] for link in links],
        "counts": {
            "bus_carriers": len(bus_names),
            "generators": len(generators),
            "storage": len(storage),
            "links": len(links),
        },
    }
    return ChartPayload(data=data, summary=summary, notes=notes)


# ── capacity map and bars ─────────────────────────────────────────────────


def capacity_map_data(
    record_path: Path, bus_carrier: str | None, quantity: Quantity
) -> ChartPayload:
    """Installed or optimised capacity per location and carrier, in GW."""
    metrics = network_map_metrics(record_path, bus_carrier)
    if quantity == "optimal" and not metrics["has_results"]:
        msg = "the network is not solved; draw the installed capacity instead"
        raise ChartDataError(msg)
    values = (
        metrics["buses"]["optimal_capacity"]
        if quantity == "optimal"
        else metrics["buses"]["installed_capacity"]
    ) or []
    buses, _ = _bus_carriers(record_path)
    located = resolve_bus_locations(buses)
    location_of = dict(zip(located["name"], located["_location"], strict=True))
    xy_of: dict[str, tuple[float, float]] = {}
    for location, x, y in located[["_location", "_x", "_y"]].itertuples(index=False):
        if (
            isinstance(x, float)
            and isinstance(y, float)
            and math.isfinite(x)
            and math.isfinite(y)
        ):
            xy_of.setdefault(str(location), (float(x), float(y)))

    per_location: dict[str, dict[str, float]] = {}
    dropped: set[str] = set()
    for bus, carrier, value in zip(
        metrics["buses"]["bus"], metrics["buses"]["carrier"], values, strict=True
    ):
        if value is None or value <= 0:
            continue
        location = location_of.get(bus, bus)
        if location not in xy_of:
            dropped.add(location)
            continue
        per_location.setdefault(location, {})
        per_location[location][carrier] = (
            per_location[location].get(carrier, 0.0) + value / _GW
        )
    if not per_location:
        msg = "no bus with coordinates carries capacity to map"
        raise ChartDataError(msg)
    entries = [
        {
            "name": location,
            "lon": xy_of[location][0],
            "lat": xy_of[location][1],
            "capacity": {c: _round(v) for c, v in capacity.items() if v > 0},
        }
        for location, capacity in sorted(per_location.items())
    ]
    totals: dict[str, float] = {}
    for capacity in per_location.values():
        for carrier, value in capacity.items():
            totals[carrier] = totals.get(carrier, 0.0) + value
    notes = (
        [f"{len(dropped)} location(s) without coordinates left off the map"]
        if dropped
        else []
    )
    summary = {
        "bus_carrier": metrics["carrier"],
        "quantity": quantity,
        "unit": "GW",
        "buses": len(entries),
        "totals_gw": {c: _round(v) for c, v in _top(totals).items()},
    }
    return ChartPayload(
        data={"buses": entries, "unit": "GW"}, summary=summary, notes=notes
    )


def _metrics_by_carrier(
    record_path: Path, group: list[str]
) -> tuple[dict[str, float], dict[str, float], bool]:
    """Installed and optimised capacity per carrier over the bus carriers of
    `group`, in GW, transmission carriers and input-side ports left out."""
    installed: dict[str, float] = {}
    optimal: dict[str, float] = {}
    solved = False
    for bus_carrier in group:
        metrics = network_map_metrics(record_path, bus_carrier)
        solved = solved or metrics["has_results"]
        transmission = set(metrics["transmission_carriers"])
        buses = metrics["buses"]
        optimal_values = buses["optimal_capacity"] or [None] * len(buses["carrier"])
        for carrier, value, opt in zip(
            buses["carrier"], buses["installed_capacity"], optimal_values, strict=True
        ):
            if carrier in transmission or not _is_name(carrier):
                continue
            if value is not None and value > 0:
                installed[carrier] = installed.get(carrier, 0.0) + value / _GW
            if opt is not None and opt > 0:
                optimal[carrier] = optimal.get(carrier, 0.0) + opt / _GW
    return installed, optimal, solved


# The chart's names for the two capacity quantities: what the network
# came with, and what the optimisation built on top.
BROWNFIELD = "brownfield"
MODEL_INVESTMENT = "model investment"


def capacity_bars_data(
    record_path: Path, bus_carrier: str | None, quantity: Quantity
) -> ChartPayload:
    """Capacity by carrier on the electricity buses (or the one named), in GW.

    Every bar takes its carrier's colour; the brownfield and the model
    investment bar of a carrier are told apart by shading.
    """
    group = _electricity_group(record_path, bus_carrier)
    if bus_carrier is not None:
        with record_sql(record_path) as sql:
            non_energy = _non_energy_bus_carriers(sql)
        mass = [c for c in group if c in non_energy]
        if mass:
            listed = ", ".join(f"{c} ({non_energy[c]})" for c in mass)
            msg = (
                f"{listed} carries mass, not energy: its links are sized in tonnes "
                "per hour and have no GW capacity to chart"
            )
            raise ChartDataError(msg)
    installed, optimal, solved = _metrics_by_carrier(record_path, group)
    if quantity == "optimal" and not solved:
        msg = "the network is not solved; draw the installed capacity instead"
        raise ChartDataError(msg)
    lead = optimal if quantity == "optimal" else installed
    carriers = sorted(set(installed) | set(optimal), key=lambda c: -lead.get(c, 0.0))
    if not carriers:
        msg = "no carrier carries capacity on these buses"
        raise ChartDataError(msg)
    notes: list[str] = []
    if len(carriers) > MAX_BAR_CARRIERS:
        kept, folded = carriers[:MAX_BAR_CARRIERS], carriers[MAX_BAR_CARRIERS:]
        for values in (installed, optimal):
            other = sum(values.pop(c, 0.0) for c in folded)
            if other > 0:
                values["other"] = other
        carriers = [*kept, "other"]
        notes.append(f"{len(folded)} small carriers folded into other")
    series = [
        {"name": BROWNFIELD, "data": [_round(installed.get(c, 0.0)) for c in carriers]}
    ]
    if solved:
        series.append(
            {
                "name": MODEL_INVESTMENT,
                "data": [_round(optimal.get(c, 0.0)) for c in carriers],
            }
        )
    summary = {
        "bus_carrier": group[0] if len(group) == 1 else ELECTRICITY,
        "quantity": quantity,
        "unit": "GW",
        "brownfield_gw": {c: _round(v) for c, v in _top(installed).items()},
    }
    if solved:
        summary["model_investment_gw"] = {
            c: _round(v) for c, v in _top(optimal).items()
        }
    data = {
        "categories": carriers,
        "series": series,
        "unit": "GW",
        "colour_by": "category",
    }
    return ChartPayload(data=data, summary=summary, notes=notes)


# ── flows off the record ──────────────────────────────────────────────────

# `energy_balance`'s sign per one-port component: supply positive.
_ONE_PORT_SIGN: dict[str, float] = {
    "Generator": 1.0,
    "StorageUnit": 1.0,
    "Store": 1.0,
    "Load": -1.0,
}
_FLOW_COLUMNS = ["component", "name", "carrier", "bus_carrier", "snapshot", "value"]
_MAX_LINK_PORTS = 6


def _require_results(sql: RecordSQL) -> None:
    if not (sql.outputs & RESULT_OUTPUTS):
        msg = "the network is not solved"
        raise ChartDataError(msg)


def _carrier_of_bus(sql: RecordSQL) -> dict[str, str]:
    if "Bus" not in sql.components:
        msg = "the network has no buses to chart"
        raise ChartDataError(msg)
    # Our own `static_Bus` view name, never request input.
    buses = sql.query(f"SELECT name, carrier FROM {sql.static('Bus')}")  # noqa: S608
    return {
        str(name): str(carrier)
        for name, carrier in zip(buses["name"], buses["carrier"], strict=True)
        if _is_name(carrier)
    }


def _snapshot_hours(sql: RecordSQL) -> float:
    """Hours one snapshot stands for, from the spacing of the output rows."""
    view = sql.output("p")
    query = (
        f"SELECT DISTINCT snapshot FROM {view} "  # noqa: S608 our own view name
        "WHERE snapshot IS NOT NULL ORDER BY snapshot"
    )
    snapshots = pd.to_datetime(sql.query(query)["snapshot"])
    if len(snapshots) < 2:  # noqa: PLR2004 one snapshot has no spacing
        return 1.0
    return float(snapshots.diff().dropna().median() / pd.Timedelta(hours=1))


def _is_name_sql(column: str) -> str:
    """`_is_name` as a SQL predicate on `column`."""
    return f"{column} IS NOT NULL AND {column} NOT IN ('', '-')"


def _flows_cte(sql: RecordSQL) -> str | None:
    """A `flows` CTE: every member's contribution per snapshot, in MW, supply positive.

    Columns `component, carrier, bus_carrier, snapshot, value`. Written as SQL
    so the record's own engine does the grouping a chart wants: the long
    output rows of a sector-coupled year run to tens of millions, and reading
    them into pandas first, once per chart, took a 30 GB machine down. One-port
    members sign by `_ONE_PORT_SIGN`; a link contributes `-p_i` at every port,
    links inside one bus carrier left out. None when nothing dispatches.
    """
    if "Bus" not in sql.components:
        msg = "the network has no buses to chart"
        raise ChartDataError(msg)
    bus = sql.static("Bus")
    p = sql.output("p")
    parts: list[str] = []
    for component, sign in _ONE_PORT_SIGN.items():
        if component not in sql.components or component not in sql.connections:
            continue
        conn, static = sql.connections_of(component), sql.static(component)
        parts.append(
            f"SELECT '{component}' AS component, s.carrier, b.carrier AS bus_carrier, "  # noqa: S608 our own view names
            f"o.snapshot, o.value * {sign} AS value "
            f"FROM {p} o "
            f"JOIN {conn} c ON c.name = o.name AND c.role = 'attached' "
            f"JOIN {static} s ON s.name = o.name "
            f"LEFT JOIN {bus} b ON b.name = c.bus "
            "WHERE o.snapshot IS NOT NULL"
        )
    ctes: list[str] = []
    if "Link" in sql.components and "Link" in sql.connections:
        conn, static = sql.connections_of("Link"), sql.static("Link")
        # Port 0 is the input, then the outputs in the order pypsa wrote them.
        ctes.append(
            "link_ports AS ("  # noqa: S608 our own view names
            "SELECT c.name, b.carrier AS bus_carrier, row_number() OVER ("
            "PARTITION BY c.name ORDER BY c.role <> 'input', c.order_key) - 1 AS port "
            f"FROM {conn} c LEFT JOIN {bus} b ON b.name = c.bus)"
        )
        ctes.append(
            "converting_links AS (SELECT name FROM link_ports "
            "GROUP BY name HAVING count(DISTINCT bus_carrier) > 1)"
        )
        for port in range(_MAX_LINK_PORTS):
            attribute = f"p{port}"
            if attribute not in sql.outputs:
                break
            parts.append(
                f"SELECT 'Link' AS component, s.carrier, pt.bus_carrier, "  # noqa: S608 our own view names
                "o.snapshot, -o.value AS value "
                f"FROM {sql.output(attribute)} o "
                f"JOIN link_ports pt ON pt.name = o.name AND pt.port = {port} "
                "JOIN converting_links cv ON cv.name = o.name "
                f"JOIN {static} s ON s.name = o.name "
                "WHERE o.snapshot IS NOT NULL"
            )
    if not parts:
        return None
    ctes.append("flows AS (" + " UNION ALL ".join(parts) + ")")
    return "WITH " + ", ".join(ctes)


_NAMED_FLOWS = f"{_is_name_sql('carrier')} AND {_is_name_sql('bus_carrier')}"
# A bus unit in tonnes (`t`, `t_co2`, `Mt`): mass, not energy.
_TONNE_UNIT = re.compile(r"[kMG]?t(?:$|[_\W])", re.IGNORECASE)


def _non_energy_bus_carriers(sql: RecordSQL) -> dict[str, str]:
    """The bus carriers carrying mass rather than energy, with their unit."""
    bus = sql.static("Bus")
    columns = sql.query(f"SELECT * FROM {bus} LIMIT 0").columns  # noqa: S608 our own view name
    if "unit" not in columns:
        return {}
    rows = sql.query(f"SELECT DISTINCT carrier, unit FROM {bus}")  # noqa: S608 our own view name
    return {
        str(carrier): str(unit).strip()
        for carrier, unit in rows.itertuples(index=False)
        if isinstance(unit, str) and _TONNE_UNIT.match(unit.strip())
    }


def _flow_balance(sql: RecordSQL) -> pd.Series:
    """Summed MW per `(component, bus_carrier, carrier)`, named carriers only."""
    cte = _flows_cte(sql)
    index = ["component", "bus_carrier", "carrier"]
    if cte is None:
        return pd.Series(
            dtype=float, index=pd.MultiIndex.from_arrays([[]] * 3, names=index)
        )
    query = (
        f"{cte} SELECT component, bus_carrier, carrier, sum(value) AS value "  # noqa: S608 our own CTE
        f"FROM flows WHERE {_NAMED_FLOWS} GROUP BY 1, 2, 3"
    )
    # Sorted, since the sankey's loop breaking walks the edges in this order
    # and a GROUP BY's order is whatever the engine's hash table yields.
    return sql.query(query).set_index(index)["value"].sort_index()


def _flow_series(sql: RecordSQL, group: list[str]) -> pd.DataFrame:
    """Summed MW per carrier and snapshot on the `group` bus carriers."""
    cte = _flows_cte(sql)
    if cte is None:
        return pd.DataFrame()
    params: dict[str, object] = {f"g{i}": c for i, c in enumerate(group)}
    placeholders = ", ".join(f"${key}" for key in params)
    query = (
        f"{cte} SELECT carrier, snapshot, sum(value) AS value FROM flows "  # noqa: S608 our own CTE
        f"WHERE {_NAMED_FLOWS} AND bus_carrier IN ({placeholders}) GROUP BY 1, 2"
    )
    rows = sql.query(query, params)
    if rows.empty:
        return pd.DataFrame()
    rows["snapshot"] = pd.to_datetime(rows["snapshot"])
    return rows.pivot_table(
        index="carrier", columns="snapshot", values="value", aggfunc="sum"
    )


# ── energy flows ──────────────────────────────────────────────────────────


def _find_cycle(edges: dict[tuple[str, str], float]) -> list[tuple[str, str]] | None:
    """One directed cycle of `edges` as its edge list, None when it is a DAG."""
    out: dict[str, list[str]] = {}
    for source, target in edges:
        out.setdefault(source, []).append(target)
    state: dict[str, int] = {}
    stack: list[str] = []

    def visit(node: str) -> list[tuple[str, str]] | None:
        state[node] = 1
        stack.append(node)
        for nxt in out.get(node, []):
            if state.get(nxt, 0) == 1:
                path = stack[stack.index(nxt) :]
                return [(a, b) for a, b in zip(path, [*path[1:], nxt], strict=True)]
            if state.get(nxt, 0) == 0 and (found := visit(nxt)) is not None:
                return found
        stack.pop()
        state[node] = 2
        return None

    for node in list(out):
        if state.get(node, 0) == 0 and (found := visit(node)) is not None:
            return found
    return None


Flows = dict[tuple[str, str], float]


def _flow_node(component: str, carrier: str, bus: str, twh: float) -> str | None:
    """The node a member's `twh` on `bus` belongs to, None for a link's port
    on the bus it is named after (see `_flow_edges`)."""
    if component in {"Store", "StorageUnit"}:
        return f"{carrier} {'discharging' if twh > 0 else 'charging'}"
    if carrier != bus:
        return carrier
    if component == "Link":
        return None
    return f"{carrier} {'supply' if twh > 0 else 'load'}"


def _flow_edges(balance: pd.Series) -> tuple[Flows, dict[str, float]]:
    """Directed flows `(source, target) -> TWh` and each bus carrier's supply,
    from a balance in MWh indexed by (component, bus_carrier, carrier).

    A member is a node next to its bus carrier's node, supplying into it or
    drawing from it. A member named like its bus is that bus's own: a link
    (pypsa-eur's `land transport oil` link feeds the `land transport oil`
    bus) is the bus node itself, so its port there is no flow and its other
    ports hang off the bus; a one-port member is the bus's primary supply
    (the fossil `gas` generator) or its demand (the `rural heat` load),
    named `X supply` or `X load` by its sign; a bus fed by nothing but its
    own supply is the source itself (`uranium`, `oil primary`). A store is
    two nodes, its charging and discharging halves. A member moving energy both ways
    across one bus (a distribution link between two electricity carriers)
    keeps only the net, a draw named `X losses`, so a pass-through never
    shows as a sink of everything it carried.
    """
    supplied: Flows = {}
    drawn: Flows = {}
    supply: dict[str, float] = {}
    for (component, bus_carrier, carrier), value in balance.items():
        twh = float(value) / _TWH
        if not math.isfinite(twh) or abs(twh) < _EPS:
            continue
        bus = _fold_electricity(str(bus_carrier))
        node = _flow_node(str(component), str(carrier), bus, twh)
        if node is None:
            # The bus's own link: what it puts in is the bus's supply still.
            if twh > 0:
                supply[bus] = supply.get(bus, 0.0) + twh
            continue
        side = supplied if twh > 0 else drawn
        side[node, bus] = side.get((node, bus), 0.0) + abs(twh)
    flows: Flows = {}
    for node, bus in sorted(set(supplied) | set(drawn)):
        net = supplied.get((node, bus), 0.0) - drawn.get((node, bus), 0.0)
        if abs(net) < _EPS:
            continue
        if net > 0:
            flows[node, bus] = net
            supply[bus] = supply.get(bus, 0.0) + net
        elif (node, bus) in supplied:
            flows[bus, f"{node} losses"] = -net
        else:
            flows[bus, node] = -net
    fed_by: dict[str, set[str]] = {}
    for source, target in flows:
        fed_by.setdefault(target, set()).add(source)
    for bus, sources in fed_by.items():
        if sources == {f"{bus} supply"}:
            del flows[f"{bus} supply", bus]
    return flows, supply


def _drop_small(
    flows: Flows, supply: dict[str, float], *, floor: float | None = None
) -> tuple[Flows, int, float]:
    """`flows` without those under `MIN_FLOW_SHARE` of their bus's supply
    (or under `floor` TWh, one threshold for every edge, when given), with
    how many were left out and the TWh they carried."""
    kept: Flows = {}
    dropped, twh = 0, 0.0
    for (source, target), value in flows.items():
        bus = target if target in supply else source
        threshold = (
            floor if floor is not None else MIN_FLOW_SHARE * supply.get(bus, 0.0)
        )
        if value < threshold:
            dropped += 1
            twh += value
            continue
        kept[source, target] = value
    return kept, dropped, twh


def _neighbourhood(flows: Flows, focus: str) -> Flows:
    """`flows` cut down to the `focus` bus and its neighbourhood: what
    supplies it and what draws from it, plus one hop beyond on each side,
    what feeds a supplier and where a user's output goes. A supplier's other
    outputs and a user's other inputs stay out."""
    suppliers = {s for (s, t) in flows if t == focus}
    users = {t for (s, t) in flows if s == focus}
    if not suppliers and not users:
        msg = f"nothing supplies or draws {focus}"
        raise ChartDataError(msg)
    return {
        (source, target): value
        for (source, target), value in flows.items()
        if focus in (source, target) or target in suppliers or source in users
    }


def _split_shared_buses(flows: Flows, focus: str) -> tuple[Flows, list[str]]:
    """A neighbourhood's bus on both outer sides (H2, fed by SMR and feeding
    Sabatier) would close a loop through the focus, so it is drawn twice,
    `from X` left and `to X` right; the buses drawn so are returned."""
    suppliers = {s for (s, t) in flows if t == focus}
    users = {t for (s, t) in flows if s == focus}
    left = {s for (s, t) in flows if t in suppliers}
    right = {t for (s, t) in flows if s in users}
    twice = sorted(left & right)
    if not twice:
        return flows, []
    split: Flows = {}
    for (source, target), value in flows.items():
        if source in twice and target in suppliers:
            source = f"from {source}"  # noqa: PLW2901 the renamed node
        elif target in twice and source in users:
            target = f"to {target}"  # noqa: PLW2901 the renamed node
        split[source, target] = value
    return split, twice


def _scope_flows(flows: Flows, focus: str) -> tuple[Flows, list[str]]:
    """`_neighbourhood` with its shared buses split: the scoped chart's flows."""
    return _split_shared_buses(_neighbourhood(flows, focus), focus)


def _dropped_note(dropped: int, twh: float) -> str:
    return (
        f"{dropped} flows under {MIN_FLOW_SHARE:.1%} of their bus's supply "
        f"left out ({_round(twh)} TWh)"
    )


def _sankey_links(
    edges: Flows, supply: dict[str, float], *, floor: float | None = None
) -> tuple[Flows, list[dict[str, Any]], list[str]]:
    """`edges` as a sankey's links, biggest first: the small flows left out
    (under `floor` TWh when given, see `_drop_small`) and every loop broken
    at its weakest edge, each noted. A broken loop's flow stays visible,
    ending in a leaf that names where it returns to (a battery's discharge,
    `back to electricity`)."""
    notes: list[str] = []
    kept, dropped, dropped_twh = _drop_small(edges, supply, floor=floor)
    if dropped:
        notes.append(_dropped_note(dropped, dropped_twh))
    while (cycle := _find_cycle(kept)) is not None:
        # Rounded to a MWh with the edge as tie-break: a member whose supply
        # into a bus equals its withdrawal is a tie the summation order must
        # not decide.
        source, target = min(cycle, key=lambda e: (round(kept[e], 6), e))
        back = f"back to {target}"
        kept[source, back] = kept.get((source, back), 0.0) + kept.pop((source, target))
        notes.append(f"loop broken at {source} -> {target}, drawn as {back!r}")
    links = [
        {"source": s, "target": t, "value": _round(v)}
        for (s, t), v in sorted(kept.items(), key=lambda kv: -kv[1])
        if v > 0
    ]
    return kept, links, notes


def energy_flows_data(
    record_path: Path, bus_carrier: str | None = None
) -> ChartPayload:
    """The year's energy balance as flows between carriers, in TWh.

    The whole network by default; with `bus_carrier` that carrier's part
    alone: what supplies it, what draws from it, and one hop beyond on each
    side (`_scope_flows`), the electricity carriers folded into one. Only
    energy buses take part: a bus in tonnes (co2, steel) is mass, so the
    emissions a link vents and the steel a furnace makes are no flows here,
    and the note says which carriers were left out. Nor is a flow under
    `MIN_FLOW_SHARE` of its bus's supply drawn (of the focus bus's supply,
    when scoped): left out, counted in the note, never folded into a shared
    "other" node that would tie every bus to every other.
    """
    focus: str | None = None
    if bus_carrier is not None:
        focus = _fold_electricity(_electricity_group(record_path, bus_carrier)[0])
    with record_sql(record_path) as sql:
        _require_results(sql)
        balance = _flow_balance(sql)
        hours = _snapshot_hours(sql)
        non_energy = _non_energy_bus_carriers(sql)
    notes: list[str] = []
    if non_energy:
        on_mass = balance.index.get_level_values("bus_carrier").isin(non_energy)
        balance = balance[~on_mass]
        listed = ", ".join(f"{c} ({u})" for c, u in sorted(non_energy.items()))
        notes.append(f"mass carriers left out, not energy: {listed}")
    edges, supply = _flow_edges(balance * hours)
    if not edges:
        msg = "the network moves no energy"
        raise ChartDataError(msg)
    if focus is not None:
        return _scoped_flows_payload(edges, supply, focus, hours, notes)
    kept, links, link_notes = _sankey_links(edges, supply)
    notes.extend(link_notes)
    nodes = {name for edge in kept for name in edge}
    if len(nodes) > _MANY_FLOW_NODES:
        notes.append(
            f"{len(nodes)} nodes: a reader follows one carrier at a time; "
            "bus_carrier draws one carrier's part"
        )
    top_sources: dict[str, dict[str, float]] = {}
    for (source, target), value in kept.items():
        if target in supply:
            top_sources.setdefault(target, {})[source] = value
    summary = {
        "unit": "TWh",
        "hours_per_snapshot": hours,
        "supply_twh": {b: _round(v) for b, v in sorted(supply.items())},
        "top_sources": {
            b: {c: _round(v) for c, v in _top(sources, 5).items()}
            for b, sources in top_sources.items()
        },
    }
    return ChartPayload(
        data={"links": links, "unit": "TWh"}, summary=summary, notes=notes
    )


def _scoped_flows_payload(
    edges: Flows,
    supply: dict[str, float],
    focus: str,
    hours: float,
    notes: list[str],
) -> ChartPayload:
    """`energy_flows_data` scoped to `focus`: its sources and uses with the
    hop beyond each in the summary, the scope notes first."""
    # Slivers go first, by the focus bus's supply, so a bus is split only
    # when both its halves are drawn; nothing is left for the floor after.
    floor = MIN_FLOW_SHARE * supply.get(focus, 0.0)
    sized, dropped, dropped_twh = _drop_small(
        _neighbourhood(edges, focus), supply, floor=floor
    )
    split, twice = _split_shared_buses(sized, focus)
    kept, links, link_notes = _sankey_links(split, supply, floor=0.0)
    if dropped:
        link_notes.insert(0, _dropped_note(dropped, dropped_twh))
    sources = {s: v for (s, t), v in kept.items() if t == focus}
    uses = {t: v for (s, t), v in kept.items() if s == focus}
    sources_from: dict[str, dict[str, float]] = {}
    uses_into: dict[str, dict[str, float]] = {}
    for (source, target), value in kept.items():
        if target in sources:
            sources_from.setdefault(target, {})[source] = _round(value)
        elif source in uses:
            uses_into.setdefault(source, {})[target] = _round(value)
    scope_notes = [
        (
            f"scoped to {focus}: {len(sources)} sources, {len(uses)} uses, "
            "one hop beyond each"
        )
    ]
    scope_notes.extend(
        f"{bus} is on both sides, drawn as 'from {bus}' and 'to {bus}'" for bus in twice
    )
    summary = {
        "unit": "TWh",
        "hours_per_snapshot": hours,
        "bus_carrier": focus,
        "supply_twh": _round(supply.get(focus, 0.0)),
        "sources": {s: _round(v) for s, v in _top(sources).items()},
        "uses": {u: _round(v) for u, v in _top(uses).items()},
        "sources_from": sources_from,
        "uses_into": uses_into,
    }
    return ChartPayload(
        data={"links": links, "unit": "TWh"},
        summary=summary,
        notes=[*scope_notes, *notes, *link_notes],
    )


# ── dispatch ──────────────────────────────────────────────────────────────


def dispatch_data(
    record_path: Path, bus_carrier: str | None, resample: str | None
) -> ChartPayload:
    """Supply and withdrawal per carrier over time on the electricity buses, in GW."""
    group = _electricity_group(record_path, bus_carrier)
    with record_sql(record_path) as sql:
        _require_results(sql)
        frame = _flow_series(sql, group)
    if frame.empty:
        msg = "the network supplies nothing on these buses"
        raise ChartDataError(msg)
    if not isinstance(frame.columns, pd.DatetimeIndex):
        msg = (
            "the network's snapshots are not a single time axis (investment "
            "periods); the dispatch chart needs one"
        )
        raise ChartDataError(msg)
    notes: list[str] = []
    rule = resample
    if rule is None and len(frame.columns) > MAX_DISPATCH_SNAPSHOTS:
        rule = "3h"
    if rule is not None:
        frame = frame.T.resample(rule).mean().T
        if len(frame.columns) > MAX_DISPATCH_SNAPSHOTS and resample is None:
            rule = "D"
            frame = frame.T.resample(rule).mean().T
        notes.append(f"time axis resampled to {rule} means")
    if len(frame.columns) > MAX_DISPATCH_SNAPSHOTS:
        msg = (
            f"{len(frame.columns)} snapshots after resampling; "
            "pass a coarser resample rule"
        )
        raise ChartDataError(msg)
    if len(frame.columns) < 2:  # noqa: PLR2004 the template needs a span
        msg = "the network has fewer than two snapshots"
        raise ChartDataError(msg)
    frame = frame.fillna(0.0) / _GW
    supply_df = frame.clip(lower=0.0)
    withdrawal_df = -frame.clip(upper=0.0)
    supply = {
        str(c): [_round(v) for v in row]
        for c, row in supply_df.iterrows()
        if row.max() > _EPS
    }
    withdrawal = {
        str(c): [_round(v) for v in row]
        for c, row in withdrawal_df.iterrows()
        if row.max() > _EPS
    }
    if not supply:
        msg = "the network supplies nothing on these buses"
        raise ChartDataError(msg)
    snapshots = [ts.isoformat() for ts in frame.columns]
    totals = supply_df.sum(axis=1)
    share = (totals / totals.sum() * 100).round(1) if totals.sum() > 0 else totals
    _, left_out_supply = kept_areas(supply)
    _, left_out_withdrawal = kept_areas(withdrawal)
    summary = {
        "bus_carrier": group[0] if len(group) == 1 else ELECTRICITY,
        "unit": "GW",
        "snapshots": len(snapshots),
        "peak_supply_gw": _round(supply_df.sum(axis=0).max()),
        "supply_share_pct": {
            str(c): float(v) for c, v in _top(share.to_dict()).items()
        },
        # What the chart leaves out as slivers (`MIN_AREA_SHARE` of a side),
        # so the analyst can say so without reading the template's notes.
        "left_out": {"supply": left_out_supply, "withdrawal": left_out_withdrawal},
    }
    data = {
        "snapshots": snapshots,
        "supply": supply,
        "withdrawal": withdrawal,
        "unit": "GW",
    }
    return ChartPayload(data=data, summary=summary, notes=notes)


# ── cost treemap ──────────────────────────────────────────────────────────

_COSTED: dict[str, str] = {
    "Generator": "p_nom",
    "StorageUnit": "p_nom",
    "Store": "e_nom",
    "Link": "p_nom",
}


def _link_ports(sql: RecordSQL) -> pd.DataFrame:
    """One row per link port with its `port` index: 0 the input, then the
    outputs in the order pypsa wrote them."""
    view = sql.connections_of("Link")
    query = f"SELECT name, bus, role, order_key FROM {view}"  # noqa: S608
    conns = sql.query(query)
    conns["_input"] = conns["role"] != "input"
    conns = conns.sort_values(["name", "_input", "order_key"])
    conns["port"] = conns.groupby("name").cumcount()
    return conns[["name", "bus", "port"]]


# Static cost columns read for the periodized-cost formula, present on every
# one-port and branch component's static frame.
_COST_COLUMNS = ("capital_cost", "overnight_cost", "discount_rate", "lifetime")

# The output attribute a member's realised piecewise capital cost lives under,
# summed into `capex` alongside its linear `cost`. Absent for a record with no
# piecewise costs, so `RecordSQL.output` hands back its own empty view.
_PIECEWISE_ATTRIBUTE = "capital_cost_piecewise_opt"


def _opt_column(sql: RecordSQL, attribute: str, names: pd.Series) -> pd.Series:
    """`coalesce(value, 0)` from the `output_<attribute>` view, aligned to `names`.

    A member with no row in the output frame - the record has no results, or
    its optimum never differed from the attribute's own default - reads as 0,
    never a missing value. `RecordSQL.output` hands back an empty (but
    DOUBLE-typed) view when the record holds no such output, so this never
    raises and never produces a non-numeric column.
    """
    view = sql.output(attribute)
    query = f"SELECT name, value FROM {view} WHERE snapshot IS NULL"  # noqa: S608
    frame = sql.query(query)
    by_name = frame.groupby("name")["value"].sum()
    return names.map(by_name).fillna(0.0)


def _periodized_cost(static: pd.DataFrame, nyears: float) -> pd.Series:
    """Annuitized capital cost per unit of capacity.

    Mirrors `pypsa.costs.periodized_cost`. A null or NaN `overnight_cost`
    falls back to `capital_cost` as-is (already scaled to the model horizon).
    Otherwise the overnight cost is annuitized
    over `discount_rate` and `lifetime` and scaled by `nyears`. No fom_cost
    term - the record carries none.
    """
    rate = static["discount_rate"]
    lifetime = static["lifetime"]
    zero_rate = rate == 0
    simple = 1.0 / lifetime
    standard = rate / (1.0 - (1.0 + rate) ** (-lifetime))
    annuity = standard.where(~zero_rate, simple)
    annuitized = static["overnight_cost"] * annuity * nyears
    return annuitized.where(static["overnight_cost"].notna(), static["capital_cost"])


def _member_capex(sql: RecordSQL, nyears: float) -> pd.DataFrame:
    """`(component, name, carrier, bus, capex)` per costed member, EUR/a."""
    frames = []
    for component, nom in _COSTED.items():
        if component not in sql.components or component not in sql.connections:
            continue
        static_view = sql.static(component)
        cost_columns = ", ".join(_COST_COLUMNS)
        statics = sql.query(
            f"SELECT name, carrier, {cost_columns} FROM {static_view}"  # noqa: S608
        )
        if statics.empty:
            continue
        statics["nom_opt"] = _opt_column(sql, f"{nom}_opt", statics["name"])
        piecewise = _opt_column(sql, _PIECEWISE_ATTRIBUTE, statics["name"])
        statics["capex"] = statics["nom_opt"] * (
            _periodized_cost(statics, nyears) + piecewise
        )
        conn_view = sql.connections_of(component)
        if component == "Link":
            ports = _link_ports(sql)
            home = ports[ports["port"] == 1].set_index("name")["bus"]
        else:
            query = f"SELECT name, bus FROM {conn_view} WHERE role = 'attached'"  # noqa: S608
            home = sql.query(query).set_index("name")["bus"]
        statics["bus"] = statics["name"].map(home)
        statics["component"] = component
        frames.append(statics[["component", "name", "carrier", "bus", "capex"]])
    if not frames:
        return pd.DataFrame(columns=["component", "name", "carrier", "bus", "capex"])
    return pd.concat(frames, ignore_index=True)


def _member_opex(sql: RecordSQL, hours: float) -> pd.Series:
    """Marginal cost times dispatched energy per member, EUR/a, by name.

    A link dispatches through `p0`, everything else through `p`, so a member
    with a `p0` row reads that one. A time-varying marginal cost overrides
    the static one snapshot by snapshot; no cost at all counts as zero. Summed
    by the record's engine, since the dispatch rows of a year are millions.
    """
    cost, p, p0 = sql.attribute("marginal_cost"), sql.output("p"), sql.output("p0")
    query = (
        "WITH static_cost AS ("  # noqa: S608 our own view names
        f"SELECT name, first(value) AS mc FROM {cost} "
        "WHERE snapshot IS NULL GROUP BY name), "
        "varying_cost AS ("
        f"SELECT name, snapshot, value AS mc FROM {cost} WHERE snapshot IS NOT NULL), "
        "dispatch AS ("
        f"SELECT name, snapshot, value FROM {p} "
        f"WHERE snapshot IS NOT NULL AND name NOT IN (SELECT name FROM {p0}) "
        f"UNION ALL SELECT name, snapshot, value FROM {p0} WHERE snapshot IS NOT NULL) "
        "SELECT d.name, sum(abs(d.value) * coalesce(v.mc, s.mc, 0) * $hours) AS opex "
        "FROM dispatch d "
        "LEFT JOIN varying_cost v ON v.name = d.name AND v.snapshot = d.snapshot "
        "LEFT JOIN static_cost s ON s.name = d.name "
        "GROUP BY d.name"
    )
    return sql.query(query, {"hours": hours}).set_index("name")["opex"]


@dataclass(frozen=True)
class CarrierCosts:
    """A solved network's cost per carrier in bn EUR, capex and opex apart.

    Both halves span the same horizon, the stored snapshots at `hours` each
    (the record carries no snapshot weightings, so the spacing stands in):
    the capex annuity is scaled over `snapshots * hours / 8760` years and the
    opex sums dispatch times marginal cost times `hours`. `sectors` weights
    each carrier by the absolute cost of its members on each sector's buses,
    so `_heaviest` names the sector it mostly serves.
    """

    cost: dict[str, float]
    capex: dict[str, float]
    opex: dict[str, float]
    sectors: dict[str, dict[str, float]]
    snapshots: int
    hours: float

    @property
    def total(self) -> float:
        """The annual system cost: every carrier's cost above zero, summed."""
        return sum(v for v in self.cost.values() if v > 0)

    @property
    def basis(self) -> str:
        """What the numbers stand on, for the summary."""
        return (
            f"capex plus opex over the {self.snapshots} stored snapshots at "
            f"{_round(self.hours)} h each; the record carries no snapshot "
            "weightings and no objective"
        )


def _carrier_costs(record_path: Path) -> CarrierCosts:
    """The network's cost per carrier, capex and opex apart (`CarrierCosts`)."""
    with record_sql(record_path) as sql:
        _require_results(sql)
        carrier_of_bus = _carrier_of_bus(sql)
        hours = _snapshot_hours(sql)
        snapshots = sql.snapshot_count
        nyears = snapshots * hours / HOURS_PER_YEAR
        members = _member_capex(sql, nyears)
        opex = _member_opex(sql, hours)
    members["opex"] = members["name"].map(opex).fillna(0.0) / _BN
    members["capex"] = members["capex"].fillna(0.0) / _BN
    members["cost"] = members["capex"] + members["opex"]
    members["bus_carrier"] = members["bus"].map(carrier_of_bus)
    members = members[members["carrier"].map(_is_name)]
    cost: dict[str, float] = {}
    capex: dict[str, float] = {}
    opex_by: dict[str, float] = {}
    sector_weight: dict[str, dict[str, float]] = {}
    for row in members.itertuples(index=False):
        value = float(row.cost)
        if not math.isfinite(value) or abs(value) < _EPS:
            continue
        carrier = str(row.carrier)
        cost[carrier] = cost.get(carrier, 0.0) + value
        capex[carrier] = capex.get(carrier, 0.0) + float(row.capex)
        opex_by[carrier] = opex_by.get(carrier, 0.0) + float(row.opex)
        bus_carrier = row.bus_carrier if _is_name(row.bus_carrier) else ""
        if sector := sector_of(_fold_electricity(str(bus_carrier))):
            weights = sector_weight.setdefault(carrier, {})
            weights[sector] = weights.get(sector, 0.0) + abs(value)
    if not cost:
        msg = "the network carries no cost"
        raise ChartDataError(msg)
    return CarrierCosts(cost, capex, opex_by, sector_weight, snapshots, hours)


def _cost_totals(costs: CarrierCosts) -> dict[str, Any]:
    """The summary's total and its two halves, with what they stand on."""
    return {
        "total_bn_eur": _round(costs.total),
        "capex_bn_eur": _round(sum(costs.capex.values())),
        "opex_bn_eur": _round(sum(costs.opex.values())),
        "basis": costs.basis,
    }


def cost_treemap_data(record_path: Path) -> ChartPayload:
    """Annual system cost by carrier, sectored by the bus carrier each serves."""
    costs = _carrier_costs(record_path)
    items = [
        {
            "name": carrier,
            "sector": _heaviest(costs.sectors[carrier])
            if carrier in costs.sectors
            else None,
            "value": _round(value),
        }
        for carrier, value in sorted(costs.cost.items(), key=lambda kv: -abs(kv[1]))
    ]
    summary = {
        "unit": "bn EUR/a",
        **_cost_totals(costs),
        "top_costs_bn_eur": {c: _round(v) for c, v in _top(costs.cost).items()},
    }
    return ChartPayload(
        data={"items": items, "unit": "bn EUR/a", "colour_by": "sector"},
        summary=summary,
    )


def _heaviest(weights: dict[str, float]) -> str:
    return max(weights.items(), key=lambda kv: kv[1])[0]


# A carrier under this share of the network's absolute cost folds into
# "other", so the stack shows every carrier of size and the legend stays
# readable; the fold-up itself stays a sliver by construction.
_COST_FOLD_SHARE = 0.005
_COST_OTHER = "other"


def cost_bars_data(record_path: Path, label: str) -> ChartPayload:
    """Annual system cost as one stack labelled `label`, one block per carrier.

    Every carrier of size is its own block, biggest first, a revenue below
    zero; only carriers under `_COST_FOLD_SHARE` of the absolute total (and
    any past the figure's series cap) fold into "other". The summary names
    what the fold-up holds, so the analyst can say so.
    """
    costs = _carrier_costs(record_path)
    by_carrier = costs.cost
    ordered = sorted(by_carrier.items(), key=lambda kv: -abs(kv[1]))
    total = sum(abs(v) for _, v in ordered)
    cutoff = _COST_FOLD_SHARE * total
    kept = [(c, v) for c, v in ordered if abs(v) >= cutoff][: MAX_SERIES - 1]
    folded = ordered[len(kept) :]
    components = [{"name": c, "data": [_round(v)]} for c, v in kept]
    if folded:
        components.append(
            {"name": _COST_OTHER, "data": [_round(sum(v for _, v in folded))]}
        )
    summary = {
        "unit": "bn EUR/a",
        **_cost_totals(costs),
        "top_costs_bn_eur": {c: _round(v) for c, v in _top(by_carrier).items()},
        "other_carriers": [c for c, _ in folded],
    }
    return ChartPayload(
        data={"scenarios": [label], "components": components, "unit": "bn EUR/a"},
        summary=summary,
    )


# ── comparisons across networks ───────────────────────────────────────────

# A record and the label its bars carry in a comparison.
type Member = tuple[Path, str]


def _compared_carriers(values: Sequence[dict[str, float]]) -> list[str]:
    """The category order of a comparison: the reference's carriers by its own
    value, then carriers only the others hold by their largest value."""
    reference = values[0]
    lead = sorted(reference, key=lambda c: -reference[c])
    rest = {c for v in values[1:] for c in v} - set(reference)
    return [*lead, *sorted(rest, key=lambda c: -max(v.get(c, 0.0) for v in values))]


def capacity_compare_data(
    members: Sequence[Member], bus_carrier: str | None, quantity: Quantity
) -> ChartPayload:
    """Capacity by carrier on the electricity buses (or the one named) across
    several networks, one bar per network and carrier, in GW.

    The first member is the reference: its carriers lead the category order,
    by its own value, and the summary's deltas are against it. A carrier a
    network lacks reads 0; past `MAX_BAR_CARRIERS` the rest fold into one
    "other" bar per network. "optimal" needs every network solved, since a
    bar of what a network came with beside bars of what others built would
    read as a comparison it is not.
    """
    labels = [label for _, label in members]
    values: list[dict[str, float]] = []
    unsolved: list[str] = []
    group: list[str] = []
    for path, label in members:
        try:
            group = _electricity_group(path, bus_carrier)
        except UnknownBusCarrierError as exc:
            msg = f"{label} has no {bus_carrier} buses"
            raise ChartDataError(msg) from exc
        installed, optimal, solved = _metrics_by_carrier(path, group)
        if not solved:
            unsolved.append(label)
        values.append(optimal if quantity == "optimal" else installed)
    if quantity == "optimal" and unsolved:
        msg = (
            f"optimal capacity needs every network solved, and {', '.join(unsolved)} "
            "not; draw the installed capacity instead"
        )
        raise ChartDataError(msg)
    carriers = _compared_carriers(values)
    if not carriers:
        msg = "no carrier carries capacity on these buses"
        raise ChartDataError(msg)
    notes: list[str] = []
    if len(carriers) > MAX_BAR_CARRIERS:
        kept, folded = carriers[:MAX_BAR_CARRIERS], carriers[MAX_BAR_CARRIERS:]
        for by_carrier in values:
            other = sum(by_carrier.pop(c, 0.0) for c in folded)
            if other > 0:
                by_carrier["other"] = other
        carriers = [*kept, "other"] if any("other" in v for v in values) else kept
        notes.append(f"{len(folded)} small carriers folded into other")
    series = [
        {"name": label, "data": [_round(v.get(c, 0.0)) for c in carriers]}
        for label, v in zip(labels, values, strict=True)
    ]
    reference = values[0]
    summary = {
        "bus_carrier": group[0] if len(group) == 1 else ELECTRICITY,
        "quantity": quantity,
        "unit": "GW",
        "reference": labels[0],
        "totals_gw": {
            label: _round(sum(v.values()))
            for label, v in zip(labels, values, strict=True)
        },
        "deltas_gw": {
            label: {
                c: _round(d)
                for c, d in _top(
                    {c: v.get(c, 0.0) - reference.get(c, 0.0) for c in carriers}
                ).items()
            }
            for label, v in zip(labels[1:], values[1:], strict=True)
        },
    }
    data = {"categories": carriers, "series": series, "unit": "GW"}
    return ChartPayload(data=data, summary=summary, notes=notes)


def cost_compare_data(members: Sequence[Member]) -> ChartPayload:
    """Annual system cost across several networks, one stack per network in
    the given order, one block per carrier.

    A carrier is kept apart when it is of size (`_COST_FOLD_SHARE` of the
    absolute total) in any one network, so a block reads as zero where a
    network lacks it rather than vanishing; the rest fold into "other" per
    network. The summary carries each network's total and its delta against
    the first, the reference.
    """
    labels = [label for _, label in members]
    costs: list[dict[str, float]] = []
    for path, label in members:
        try:
            by_carrier = _carrier_costs(path).cost
        except ChartDataError as exc:
            msg = f"{label}: {exc.detail}"
            raise ChartDataError(msg) from exc
        costs.append(by_carrier)
    of_size: set[str] = set()
    for by_carrier in costs:
        cutoff = _COST_FOLD_SHARE * sum(abs(v) for v in by_carrier.values())
        of_size |= {c for c, v in by_carrier.items() if abs(v) >= cutoff}
    weight = {c: sum(abs(v.get(c, 0.0)) for v in costs) for c in of_size}
    kept = sorted(weight, key=lambda c: -weight[c])[: MAX_SERIES - 1]
    folded = sorted({c for v in costs for c in v} - set(kept))
    components = [
        {"name": c, "data": [_round(v.get(c, 0.0)) for v in costs]} for c in kept
    ]
    other = [
        sum(v for c, v in by_carrier.items() if c in folded) for by_carrier in costs
    ]
    if any(abs(o) >= _EPS for o in other):
        components.append({"name": _COST_OTHER, "data": [_round(o) for o in other]})
    totals = [sum(v for v in by_carrier.values() if v > 0) for by_carrier in costs]
    summary = {
        "unit": "bn EUR/a",
        "reference": labels[0],
        "totals_bn_eur": {
            label: _round(t) for label, t in zip(labels, totals, strict=True)
        },
        "deltas_bn_eur": {
            label: _round(t - totals[0])
            for label, t in zip(labels[1:], totals[1:], strict=True)
        },
        "top_costs_bn_eur": {
            label: {c: _round(v) for c, v in _top(by_carrier).items()}
            for label, by_carrier in zip(labels, costs, strict=True)
        },
        "other_carriers": folded,
    }
    data = {"scenarios": labels, "components": components, "unit": "bn EUR/a"}
    return ChartPayload(data=data, summary=summary)
