"""The map lens' capacity metrics, per bus/carrier and per transmission branch.

Pure pandas over `kernel.record_views.record_sql`, the only door onto the record's
DuckDB connection. Never builds a `pypsa.Network`, proven equal to
`n.statistics.installed_capacity` for the fixtures in `tests/test_map_metrics.py`.

Vocabulary, matching the parity contract this module is built against. `X` is
the resolved bus carrier, `T(X)` its transmission carriers (the own `carrier`
of a `Line`/`Link` member with more than one port on an `X` bus - `Transformer`
carries no `carrier` attribute at all, so it never contributes to `T(X)`, and a
member with no `carrier` value is never in `T(X)` either). A member
contributes to the bus-side table at each port on an `X` bus, when active and
its own carrier is not in `T(X)`. The branch-side table lists the transmission
branches themselves (active `Line`/`Link`/`Transformer` members with more than
one port on an `X` bus), independent of `T(X)` membership.

`capex` for members priced with `overnight_cost` annuitizes over
`nyears = SUM(objective) / 8760`, the record's own `objective` snapshot
weighting. A multi-period or stochastic record is refused (`support`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, TypedDict

import numpy as np
import pandas as pd

from pypsa_app.backend.kernel.record_views import record_sql
from pypsa_app.backend.services.statistics.geo import (
    BRANCH_COMPONENTS,
    UnknownBusCarrierError,
    resolve_bus_carrier,
)
from pypsa_app.backend.services.statistics.support import require_flat_record
from pypsa_app.backend.utils.serializers import clean_float

if TYPE_CHECKING:
    from pathlib import Path

    from pypsa_app.backend.kernel.record_views import RecordSQL

__all__ = [
    "ONE_PORT_COMPONENTS",
    "RESULT_OUTPUTS",
    "MapBranchMetrics",
    "MapBusMetrics",
    "MapMetrics",
    "UnknownBusCarrierError",
    "branch_contributions",
    "branch_ports",
    "expanded_gate",
    "member_port_counts",
    "network_map_metrics",
    "one_port_contributions",
    "year_count",
]

# Own nominal-capacity attribute per one-port component. `Load` has none and
# never contributes to a capacity metric.
_ONE_PORT_NOMINAL: dict[str, str] = {
    "Generator": "p_nom",
    "StorageUnit": "p_nom",
    "Store": "e_nom",
}

# Own nominal-capacity attribute per branch component.
_BRANCH_NOMINAL: dict[str, str] = {
    "Line": "s_nom",
    "Transformer": "s_nom",
    "Link": "p_nom",
}

ONE_PORT_COMPONENTS = tuple(_ONE_PORT_NOMINAL)

UNITS: dict[str, str] = {
    "installed_capacity": "MW",
    "optimal_capacity": "MW",
    "expanded_capacity": "MW",
    "capex": "currency",
    "nominal_capacity": "MW",
}

# A record holding any of these output frames has been solved.
RESULT_OUTPUTS = frozenset({"p_nom_opt", "s_nom_opt", "e_nom_opt", "p", "p0"})

_HOURS_PER_YEAR = 8760

# Static cost columns read for the periodized-cost formula, present on every
# one-port and branch component's static frame.
_COST_COLUMNS = ("capital_cost", "overnight_cost", "discount_rate", "lifetime")

# The output attribute a member's realised piecewise capital cost lives under,
# summed into `capex` alongside its linear `cost`. Absent for a record with no
# piecewise costs, so `RecordSQL.output` hands back its own empty view.
_PIECEWISE_ATTRIBUTE = "capital_cost_piecewise_opt"


class MapBusMetrics(TypedDict):
    bus: list[str]
    carrier: list[str]
    installed_capacity: list[float | None]
    optimal_capacity: list[float | None] | None
    expanded_capacity: list[float | None] | None
    capex: list[float | None] | None


class MapBranchMetrics(TypedDict):
    name: list[str]
    component: list[str]
    carrier: list[str | None]
    nominal_capacity: list[float | None]
    optimal_capacity: list[float | None] | None
    expanded_capacity: list[float | None] | None


class MapMetrics(TypedDict):
    carrier: str | None
    has_results: bool
    units: dict[str, str]
    transmission_carriers: list[str]
    buses: MapBusMetrics
    branches: MapBranchMetrics


def year_count(sql: RecordSQL) -> float:
    """`n.nyears`: the summed `objective` weighting over the hours in a year."""
    view = sql.snapshot_weightings
    frame = sql.query(f"SELECT COALESCE(SUM(objective), 0.0) AS hours FROM {view}")  # noqa: S608
    return float(frame["hours"].iloc[0]) / _HOURS_PER_YEAR


def network_map_metrics(record_path: Path, bus_carrier: str | None) -> MapMetrics:
    """Capacity statistics for one bus carrier of the record at `record_path`.

    `bus_carrier=None` resolves to AC when the record has AC buses, else the
    first carrier by name. Raises `UnknownBusCarrierError` when `bus_carrier`
    is given and no bus carries it. A record with no buses returns the empty
    payload.

    Results-only columns (`optimal_capacity`, `expanded_capacity`, `capex`) are
    filled from the record's output frames when `has_results` is true, `None`
    otherwise.
    """
    with record_sql(record_path) as sql:
        require_flat_record(sql)
        has_results = bool(sql.outputs & RESULT_OUTPUTS)
        if "Bus" not in sql.components:
            return _empty_metrics()

        # The view name is our own `static_Bus`, never request input.
        buses = sql.query(f"SELECT name, carrier FROM {sql.static('Bus')}")  # noqa: S608
        names = sorted(buses["carrier"].dropna().unique())
        if not names:
            return _empty_metrics()
        resolved = resolve_bus_carrier(names, bus_carrier)

        carrier_of_bus = dict(zip(buses["name"], buses["carrier"], strict=True))
        nyears = year_count(sql)
        ports = branch_ports(sql, carrier_of_bus, nyears)
        member_ports = member_port_counts(ports, resolved)

        transmitting = member_ports.loc[member_ports["x_ports"] > 1, "own_carrier"]
        transmission_carriers = sorted(transmitting.dropna().unique())

        one_port = one_port_contributions(sql, carrier_of_bus, resolved, nyears)
        branch_contrib = branch_contributions(sql, ports, resolved)
        bus_metrics = _bus_metrics(
            one_port, branch_contrib, transmission_carriers, has_results=has_results
        )
        branch_metrics = _branch_metrics(member_ports, has_results=has_results)

        return MapMetrics(
            carrier=resolved,
            has_results=has_results,
            units=UNITS,
            transmission_carriers=transmission_carriers,
            buses=bus_metrics,
            branches=branch_metrics,
        )


def _empty_metrics() -> MapMetrics:
    return MapMetrics(
        carrier=None,
        has_results=False,
        units=UNITS,
        transmission_carriers=[],
        buses=MapBusMetrics(
            bus=[],
            carrier=[],
            installed_capacity=[],
            optimal_capacity=None,
            expanded_capacity=None,
            capex=None,
        ),
        branches=MapBranchMetrics(
            name=[],
            component=[],
            carrier=[],
            nominal_capacity=[],
            optimal_capacity=None,
            expanded_capacity=None,
        ),
    )


def branch_ports(
    sql: RecordSQL, carrier_of_bus: dict[str, str], nyears: float
) -> pd.DataFrame:
    """One row per port of every present branch member.

    Has columns `component`, `name`, `bus`, `role`, `order_key`, `port`
    (the port's 0-based position within its member, by connection
    `order_key`), `bus_carrier`, `own_carrier` (`None` for a component with no
    `carrier` attribute, such as `Transformer`), `nom`, `nom_opt`, `capex`,
    `active`, `weighting` (the snapshot weighting column a branch's energy
    reads, `generators`). `nom_opt` and `capex` are 0 for every member when
    the record has no results, never missing.
    """
    frames = []
    for component in BRANCH_COMPONENTS:
        if component not in sql.connections or component not in sql.components:
            continue
        # View names are our own `conn_<component>`/`static_<component>`, one
        # of the fixed component types above, never request input.
        conn_view = sql.connections_of(component)
        conns = sql.query(
            f"SELECT name, bus, role, order_key FROM {conn_view}"  # noqa: S608
        )
        if conns.empty:
            continue
        conns = conns.sort_values("order_key")
        conns["port"] = conns.groupby("name").cumcount()
        static_view = sql.static(component)
        statics = sql.query(f"SELECT * FROM {static_view}")  # noqa: S608
        nom_col = _BRANCH_NOMINAL[component]
        statics = statics.assign(
            # Transformer carries no `carrier` attribute at all.
            own_carrier=statics["carrier"] if "carrier" in statics.columns else None,
            active=statics["active"],
            nom=statics[nom_col],
            nom_opt=_opt_column(sql, f"{nom_col}_opt", statics["name"]),
        )
        statics["capex"] = _capex_column(sql, statics, nyears)
        statics = statics[["name", "own_carrier", "active", "nom", "nom_opt", "capex"]]
        merged = conns.merge(statics, on="name", how="left")
        merged["bus_carrier"] = merged["bus"].map(carrier_of_bus)
        merged["component"] = component
        merged["weighting"] = "generators"
        frames.append(merged)
    if not frames:
        return pd.DataFrame(
            columns=[
                "component",
                "name",
                "bus",
                "role",
                "order_key",
                "port",
                "own_carrier",
                "active",
                "nom",
                "nom_opt",
                "capex",
                "bus_carrier",
                "weighting",
            ]
        )
    return pd.concat(frames, ignore_index=True)


def member_port_counts(ports: pd.DataFrame, resolved: str) -> pd.DataFrame:
    """One row per branch member, its `x_ports` count and its own attributes."""
    columns = [
        "component",
        "name",
        "own_carrier",
        "active",
        "nom",
        "nom_opt",
        "x_ports",
    ]
    if ports.empty:
        return pd.DataFrame(columns=columns)
    counted = ports.assign(_on_x=ports["bus_carrier"] == resolved)
    counts = counted.groupby(["component", "name"])["_on_x"].sum()
    members = ports.drop_duplicates(subset=["component", "name"]).set_index(
        ["component", "name"]
    )
    members = members.assign(x_ports=counts)
    return members.reset_index()[columns]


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


def _capex_column(sql: RecordSQL, static: pd.DataFrame, nyears: float) -> pd.Series:
    """`coalesce(nom_opt, 0) * (cost + coalesce(piecewise, 0))`, per `static` row.

    `static` already carries `nom_opt`, from `_opt_column`. No sign, no
    efficiency factor - a member's capex is the same at every port it
    contributes a bus-side row for.
    """
    cost = _periodized_cost(static, nyears)
    piecewise = _opt_column(sql, _PIECEWISE_ATTRIBUTE, static["name"])
    return static["nom_opt"] * (cost + piecewise)


def _link_output_factors(sql: RecordSQL) -> dict[tuple[str, str], float]:
    """`(name, bus) -> efficiency` for every link output port with a static value.

    pypsa names a link's per-port efficiencies `efficiency` (port 1),
    `efficiency2`, ... and the record serves each as its own `input_<column>`
    view, so every one the manifest declares is read.
    """
    factors: dict[tuple[str, str], float] = {}
    for column, spec in sql.attribute_specs("Link").items():
        if not (spec["connection"] and column.startswith("efficiency")):
            continue
        view = sql.attribute(column)  # our own `input_<column>`, not request input
        query = f"SELECT name, bus, value FROM {view} WHERE snapshot IS NULL"  # noqa: S608
        frame = sql.query(query)
        keys = zip(frame["name"], frame["bus"], strict=True)
        factors.update(zip(keys, frame["value"], strict=True))
    return factors


def one_port_contributions(
    sql: RecordSQL, carrier_of_bus: dict[str, str], resolved: str, nyears: float
) -> pd.DataFrame:
    """`(bus, carrier, active, value, opt_value, capex)` rows, one per `X`-bus port.

    `opt_value` and `capex` are 0 for every member when the record has no
    results, never missing.
    """
    frames = []
    for component, nom_col in _ONE_PORT_NOMINAL.items():
        if component not in sql.connections or component not in sql.components:
            continue
        # View names are our own, built from the fixed component list above,
        # never request input.
        conn_view = sql.connections_of(component)
        conn_query = f"SELECT name, bus FROM {conn_view} WHERE role = 'attached'"  # noqa: S608
        conns = sql.query(conn_query)
        if conns.empty:
            continue
        static_view = sql.static(component)
        cost_columns = ", ".join(_COST_COLUMNS)
        static_query = (
            f"SELECT name, carrier, active, {nom_col} AS nom, {cost_columns} "  # noqa: S608
            f"FROM {static_view}"
        )
        statics = sql.query(static_query)
        statics["nom_opt"] = _opt_column(sql, f"{nom_col}_opt", statics["name"])
        statics["capex"] = _capex_column(sql, statics, nyears)
        merged = conns.merge(statics, on="name", how="left")
        merged["active"] = merged["active"].fillna(value=True)
        merged = merged[merged["bus"].map(carrier_of_bus) == resolved]
        merged["value"] = merged["nom"]
        merged["opt_value"] = merged["nom_opt"]
        merged["component"] = component
        columns = [
            "component",
            "bus",
            "carrier",
            "active",
            "value",
            "opt_value",
            "capex",
        ]
        frames.append(merged[columns])
    if not frames:
        return pd.DataFrame(
            columns=[
                "component",
                "bus",
                "carrier",
                "active",
                "value",
                "opt_value",
                "capex",
            ]
        )
    return pd.concat(frames, ignore_index=True)


def branch_contributions(
    sql: RecordSQL, ports: pd.DataFrame, resolved: str
) -> pd.DataFrame:
    """`(bus, carrier, active, value, opt_value, capex)` rows, one per branch port on X.

    `value`/`opt_value` carry the signed, efficiency-weighted port factor.
    `capex` is the member's own value unchanged, the same at every port row.
    """
    on_x = ports[ports["bus_carrier"] == resolved]
    if on_x.empty:
        return pd.DataFrame(
            columns=[
                "component",
                "bus",
                "carrier",
                "active",
                "value",
                "opt_value",
                "capex",
            ]
        )
    factors = _link_output_factors(sql)

    out = on_x.copy()
    factor = np.where(out["role"] == "input", -1.0, 1.0)
    link_output = (out["component"] == "Link") & (out["role"] != "input")
    if link_output.any():
        pairs = zip(out["name"], out["bus"], strict=True)
        keys = pd.Series(list(pairs), index=out.index)
        # `get` keeps a stored NaN efficiency as NaN (the sum skips it, like
        # pypsa), where `fillna(1.0)` would wrongly count it as full efficiency.
        factor = np.where(
            link_output, keys.map(lambda key: factors.get(key, 1.0)), factor
        )
    out["value"] = out["nom"] * factor
    out["opt_value"] = out["nom_opt"] * factor
    return out.rename(columns={"own_carrier": "carrier"})[
        ["component", "bus", "carrier", "active", "value", "opt_value", "capex"]
    ]


def expanded_gate(kept: pd.DataFrame) -> pd.DataFrame:
    """`(bus, carrier, expanded)`, the abs gate applied per component first.

    Mirrors `n.statistics.expanded_capacity`, which computes
    `(optimal - installed).where(optimal.abs() > installed.abs(), 0)` on a
    `(component, bus, carrier)` index and only then sums over component. Gating
    the cross-component total instead would let one component's shrink mask
    another's expansion at the same bus and carrier.
    """
    per_component = kept.groupby(["component", "bus", "carrier"], dropna=False)[
        ["value", "opt_value"]
    ].sum()
    exceeds = per_component["opt_value"].abs() > per_component["value"].abs()
    per_component["expanded"] = (
        per_component["opt_value"] - per_component["value"]
    ).where(exceeds, 0.0)
    return (
        per_component["expanded"].groupby(level=["bus", "carrier"]).sum().reset_index()
    )


def _bus_metrics(
    one_port: pd.DataFrame,
    branch: pd.DataFrame,
    transmission_carriers: list[str],
    *,
    has_results: bool,
) -> MapBusMetrics:
    combined = pd.concat([one_port, branch], ignore_index=True)
    if combined.empty:
        return MapBusMetrics(
            bus=[],
            carrier=[],
            installed_capacity=[],
            optimal_capacity=[] if has_results else None,
            expanded_capacity=[] if has_results else None,
            capex=[] if has_results else None,
        )
    active = combined["active"].astype(bool)
    excluded = combined["carrier"].isin(transmission_carriers)
    kept = combined[active & ~excluded].copy()
    kept["carrier"] = kept["carrier"].fillna(value="")
    grouped = (
        kept.groupby(["bus", "carrier"], dropna=False)[["value", "opt_value", "capex"]]
        .sum()
        .reset_index()
        .sort_values(["bus", "carrier"])
    )
    grouped = grouped.merge(expanded_gate(kept), on=["bus", "carrier"], how="left")
    nonzero = (
        (grouped["value"] != 0)
        | (grouped["opt_value"] != 0)
        | (grouped["expanded"] != 0)
        | (grouped["capex"] != 0)
    )
    grouped = grouped[nonzero]
    return MapBusMetrics(
        bus=list(grouped["bus"]),
        carrier=list(grouped["carrier"]),
        installed_capacity=[clean_float(v) for v in grouped["value"]],
        optimal_capacity=(
            [clean_float(v) for v in grouped["opt_value"]] if has_results else None
        ),
        expanded_capacity=(
            [clean_float(v) for v in grouped["expanded"]] if has_results else None
        ),
        capex=[clean_float(v) for v in grouped["capex"]] if has_results else None,
    )


def _branch_metrics(
    member_ports: pd.DataFrame, *, has_results: bool
) -> MapBranchMetrics:
    if member_ports.empty:
        return MapBranchMetrics(
            name=[],
            component=[],
            carrier=[],
            nominal_capacity=[],
            optimal_capacity=[] if has_results else None,
            expanded_capacity=[] if has_results else None,
        )
    active = member_ports["active"].astype(bool)
    transmission = member_ports[(member_ports["x_ports"] > 1) & active].sort_values(
        ["component", "name"]
    )
    exceeds = transmission["nom_opt"].abs() > transmission["nom"].abs()
    expanded = (transmission["nom_opt"] - transmission["nom"]).where(exceeds, 0.0)
    return MapBranchMetrics(
        name=list(transmission["name"]),
        component=list(transmission["component"]),
        carrier=[None if pd.isna(v) else str(v) for v in transmission["own_carrier"]],
        nominal_capacity=[clean_float(v) for v in transmission["nom"]],
        optimal_capacity=[clean_float(v) for v in transmission["nom_opt"]]
        if has_results
        else None,
        expanded_capacity=[clean_float(v) for v in expanded] if has_results else None,
    )
