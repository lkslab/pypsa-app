"""The map lens' payload, one bus carrier's locations, branches, units and conversions.

Pure pandas over the two frame readers `services.record` exposes
(`static_table`, `connection_table`). Never builds a `pypsa.Network` and never
touches the network cache, so a map read stays cheap next to the component
table endpoints it sits beside.

An attached bus, such as a hydrogen bus riding on an electricity bus' site,
shares its `location`'s canonical coordinates rather than carrying its own.
See `network_map` for the full resolution rule.
"""

from __future__ import annotations

import logging
import math
from typing import TYPE_CHECKING, Any, TypedDict

import pandas as pd
import shapely.wkt
from shapely.geometry import LineString, MultiLineString
from shapely.ops import linemerge

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services.record import connection_table, static_table
from pypsa_app.backend.utils.serializers import clean_float

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

logger = logging.getLogger(__name__)

BRANCH_COMPONENTS = ("Line", "Link", "Transformer")
ONE_PORT_COMPONENTS = ("Generator", "StorageUnit", "Store", "Load")

CAPACITY_FIELD: dict[str, str | None] = {
    "Line": "s_nom",
    "Transformer": "s_nom",
    "Link": "p_nom",
    "Generator": "p_nom",
    "StorageUnit": "p_nom",
    "Store": "e_nom",
    "Load": None,
}

# `explore()`'s own coordinate range. Outside it is a data error (a bus left
# at a placeholder value), not a place to draw.
_LON_RANGE = (-180.0, 180.0)
_LAT_RANGE = (-90.0, 90.0)


class UnknownBusCarrierError(DomainError):
    """`bus_carrier` was asked for but no bus in the network carries it."""

    status_code = 404


def resolve_bus_carrier(names: Sequence[str], requested: str | None) -> str:
    """`requested`, resolved against the bus carriers `names` actually holds.

    `None` resolves to `"AC"` when present, else the first name. Raises
    `UnknownBusCarrierError` when `requested` is given and not in `names`.
    """
    if requested is None:
        return "AC" if "AC" in names else names[0]
    if requested in names:
        return requested
    msg = f"Carrier '{requested}' has no buses"
    raise UnknownBusCarrierError(msg)


class MapCarrier(TypedDict):
    name: str
    buses: int
    branches: int


class MapLocations(TypedDict):
    name: list[str]
    bus: list[str]
    x: list[float]
    y: list[float]
    country: list[str | None]
    v_nom: list[float | None]


class MapEdges(TypedDict):
    name: list[str]
    component: list[str]
    carrier: list[str | None]
    loc0: list[str]
    loc1: list[str]
    x0: list[float]
    y0: list[float]
    x1: list[float]
    y1: list[float]
    capacity: list[float | None]
    length: list[float | None]
    geometry: list[list[list[float]] | None]


class MapUnitGroup(TypedDict):
    component: str
    carrier: str
    count: int
    capacity: float | None


class MapConversion(TypedDict):
    name: str
    carrier: str | None
    from_carrier: str
    to_carrier: str
    capacity: float | None


class MapGeo(TypedDict):
    carrier: str | None
    carriers: list[MapCarrier]
    dropped: int
    locations: MapLocations
    edges: MapEdges
    units: dict[str, list[MapUnitGroup]]
    conversions: dict[str, list[MapConversion]]


def network_map(record_path: Path, bus_carrier: str | None) -> MapGeo:
    """The map payload for one bus carrier of the record at `record_path`.

    `bus_carrier=None` resolves to AC when the network has AC buses, else the
    first carrier by name. Raises `UnknownBusCarrierError` when `bus_carrier`
    is given and no bus carries it.
    """
    buses = static_table(record_path, "Bus")
    if buses is None or buses.empty:
        return _empty_map()

    buses = _resolve_buses(buses)
    branch_ends = _branch_ends(record_path)
    carrier_of_bus = dict(zip(buses["name"], buses["carrier"], strict=True))
    branch_ends = branch_ends.assign(
        carrier0=branch_ends["bus0"].map(carrier_of_bus),
        carrier1=branch_ends["bus1"].map(carrier_of_bus),
    )

    carriers = _carrier_table(buses, branch_ends)
    names = [c["name"] for c in carriers]
    if not names:
        return _empty_map()
    resolved = resolve_bus_carrier(names, bus_carrier)

    loc_of_bus = dict(zip(buses["name"], buses["_location"], strict=True))

    chosen = buses[buses["carrier"] == resolved]
    valid = chosen["_x"].notna() & chosen["_y"].notna()
    dropped = int((~valid).sum())
    locations_df = chosen[valid].drop_duplicates(subset="_location", keep="first")

    served_buses = set(locations_df["name"])
    loc_xy = dict(
        zip(
            locations_df["_location"],
            zip(locations_df["_x"], locations_df["_y"], strict=True),
            strict=True,
        )
    )

    return MapGeo(
        carrier=resolved,
        carriers=carriers,
        dropped=dropped,
        locations=_build_locations(locations_df),
        edges=_build_edges(branch_ends, resolved, loc_of_bus, loc_xy),
        units=_build_units(record_path, served_buses, loc_of_bus),
        conversions=_build_conversions(
            branch_ends, resolved, loc_of_bus, carrier_of_bus
        ),
    )


def _empty_map() -> MapGeo:
    return MapGeo(
        carrier=None,
        carriers=[],
        dropped=0,
        locations=MapLocations(name=[], bus=[], x=[], y=[], country=[], v_nom=[]),
        edges=MapEdges(
            name=[],
            component=[],
            carrier=[],
            loc0=[],
            loc1=[],
            x0=[],
            y0=[],
            x1=[],
            y1=[],
            capacity=[],
            length=[],
            geometry=[],
        ),
        units={},
        conversions={},
    )


def _clean_str(value: Any) -> str | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    return str(value)


def _valid_xy(x: Any, y: Any) -> bool:
    """Both coordinates present, finite, and within `explore()`'s range."""
    if x is None or y is None:
        return False
    try:
        xf, yf = float(x), float(y)
    except (TypeError, ValueError):
        return False
    if math.isnan(xf) or math.isnan(yf) or math.isinf(xf) or math.isinf(yf):
        return False
    return _LON_RANGE[0] <= xf <= _LON_RANGE[1] and _LAT_RANGE[0] <= yf <= _LAT_RANGE[1]


def _parse_line_geometry(name: str, value: Any) -> list[list[float]] | None:
    """`name`'s Line `geometry` static value as `[x, y]` vertex pairs, or `None`.

    A WKT LineString parses outright; a WKT MultiLineString is kept only when
    `shapely.ops.linemerge` reduces it to one LineString. Anything else -
    missing, unparseable, empty, another geometry type, or an unmergeable
    MultiLineString - reads as `None` rather than raising, so one bad geometry
    value never fails the whole map payload. A pypsa netCDF round-trip turns
    an absent geometry into `""` rather than null, so that reads as `None`
    before ever reaching the parser - not a warning-worthy failure, just the
    common case for a partially-drawn network.

    3D WKT (`LINESTRING Z ...`) keeps only its first two ordinates, so the
    contract stays `[x, y]` pairs regardless of the source's dimensionality.
    """
    if value is None or (isinstance(value, float) and pd.isna(value)) or value == "":
        return None
    try:
        geom = shapely.wkt.loads(value)
        if isinstance(geom, MultiLineString):
            geom = linemerge(geom)
        if isinstance(geom, LineString) and not geom.is_empty:
            return [[x, y] for x, y, *_ in geom.coords]
    except Exception:
        logger.warning(
            "Could not parse branch geometry value",
            exc_info=True,
            extra={"branch": name},
        )
    return None


def _resolve_buses(buses: pd.DataFrame) -> pd.DataFrame:
    """`buses` with `_location`, `_x`, `_y` added, per the folding rule.

    A bus' location is its `location` value when the column exists and holds a
    non-empty string, else its own name. A location's coordinates are the
    named bus' own coordinates when that bus exists and they are valid, else
    the bus' own coordinates.
    """
    buses = buses.reset_index(drop=True).copy()
    if buses.empty:
        return buses.assign(_location=[], _x=[], _y=[])

    if "location" in buses.columns:
        own_name = ~buses["location"].map(lambda v: isinstance(v, str) and v != "")
        buses["_location"] = buses["location"].mask(own_name, buses["name"])
    else:
        buses["_location"] = buses["name"]

    bus_xy = {
        name: (float(x), float(y))
        for name, x, y in zip(buses["name"], buses["x"], buses["y"], strict=True)
        if _valid_xy(x, y)
    }

    xs: list[float] = []
    ys: list[float] = []
    for location, x, y in zip(buses["_location"], buses["x"], buses["y"], strict=True):
        if location in bus_xy:
            rx, ry = bus_xy[location]
        elif _valid_xy(x, y):
            rx, ry = float(x), float(y)
        else:
            rx, ry = math.nan, math.nan
        xs.append(rx)
        ys.append(ry)
    buses["_x"] = xs
    buses["_y"] = ys
    return buses


def _carrier_table(buses: pd.DataFrame, branch_ends: pd.DataFrame) -> list[MapCarrier]:
    """Every distinct non-null bus carrier, with its bus and branch counts."""
    counts = buses["carrier"].dropna().value_counts()
    if branch_ends.empty:
        branch_counts = pd.Series(dtype="int64")
    else:
        matched = branch_ends[branch_ends["carrier0"] == branch_ends["carrier1"]]
        branch_counts = matched["carrier0"].dropna().value_counts()
    return [
        MapCarrier(
            name=name, buses=int(counts[name]), branches=int(branch_counts.get(name, 0))
        )
        for name in sorted(counts.index)
    ]


def _pair_ports(conns: pd.DataFrame) -> pd.DataFrame:
    """One row per name, its `role == "input"` bus and first `role == "output"` bus.

    "First" by `order_key`, which mirrors datarecord's own port order, so a
    multi-port link's `bus2` onward never displaces `bus1`.
    """
    ordered = conns.sort_values("order_key")
    inputs = ordered[ordered["role"] == "input"].drop_duplicates("name", keep="first")
    outputs = ordered[ordered["role"] == "output"].drop_duplicates("name", keep="first")
    return (
        inputs[["name", "bus"]]
        .rename(columns={"bus": "bus0"})
        .merge(
            outputs[["name", "bus"]].rename(columns={"bus": "bus1"}),
            on="name",
            how="inner",
        )
    )


_BRANCH_END_COLUMNS = [
    "name",
    "component",
    "bus0",
    "bus1",
    "carrier",
    "capacity",
    "length",
    "geometry",
]


def _branch_ends(record_path: Path) -> pd.DataFrame:
    """Every branch as one row, its two ends, own carrier, capacity and length."""
    frames = []
    for component in BRANCH_COMPONENTS:
        conns = connection_table(record_path, component)
        if conns is None or conns.empty:
            continue
        pairs = _pair_ports(conns)
        if pairs.empty:
            continue
        statics = static_table(record_path, component)
        if statics is not None:
            pairs = pairs.merge(statics, on="name", how="left")
        pairs["component"] = component
        capacity_col = CAPACITY_FIELD[component]
        pairs["capacity"] = (
            pairs[capacity_col]
            if capacity_col and capacity_col in pairs.columns
            else None
        )
        if "length" not in pairs.columns:
            pairs["length"] = None
        if "carrier" not in pairs.columns:
            pairs["carrier"] = None
        if "geometry" not in pairs.columns:
            pairs["geometry"] = None
        frames.append(pairs[_BRANCH_END_COLUMNS])
    if not frames:
        return pd.DataFrame(columns=[*_BRANCH_END_COLUMNS, "carrier0", "carrier1"])
    return pd.concat(frames, ignore_index=True)


def _build_locations(df: pd.DataFrame) -> MapLocations:
    has_country = "country" in df.columns
    has_v_nom = "v_nom" in df.columns
    return MapLocations(
        name=list(df["_location"]),
        bus=list(df["name"]),
        x=[float(v) for v in df["_x"]],
        y=[float(v) for v in df["_y"]],
        country=[_clean_str(v) for v in df["country"]]
        if has_country
        else [None] * len(df),
        v_nom=[clean_float(v) for v in df["v_nom"]] if has_v_nom else [None] * len(df),
    )


def _build_edges(
    branch_ends: pd.DataFrame,
    resolved: str,
    loc_of_bus: dict[str, str],
    loc_xy: dict[str, tuple[float, float]],
) -> MapEdges:
    matched = branch_ends[
        (branch_ends["carrier0"] == resolved) & (branch_ends["carrier1"] == resolved)
    ]
    edges = MapEdges(
        name=[],
        component=[],
        carrier=[],
        loc0=[],
        loc1=[],
        x0=[],
        y0=[],
        x1=[],
        y1=[],
        capacity=[],
        length=[],
        geometry=[],
    )
    for rec in matched.to_dict("records"):
        loc0 = loc_of_bus.get(rec["bus0"])
        loc1 = loc_of_bus.get(rec["bus1"])
        if loc0 is None or loc1 is None or loc0 == loc1:
            continue
        if loc0 not in loc_xy or loc1 not in loc_xy:
            continue
        edges["name"].append(rec["name"])
        edges["component"].append(rec["component"])
        edges["carrier"].append(_clean_str(rec.get("carrier")))
        edges["loc0"].append(loc0)
        edges["loc1"].append(loc1)
        x0, y0 = loc_xy[loc0]
        x1, y1 = loc_xy[loc1]
        edges["x0"].append(x0)
        edges["y0"].append(y0)
        edges["x1"].append(x1)
        edges["y1"].append(y1)
        edges["capacity"].append(clean_float(rec.get("capacity")))
        edges["length"].append(clean_float(rec.get("length")))
        geometry = (
            _parse_line_geometry(rec["name"], rec.get("geometry"))
            if rec["component"] == "Line"
            else None
        )
        edges["geometry"].append(geometry)
    return edges


def _build_conversions(
    branch_ends: pd.DataFrame,
    resolved: str,
    loc_of_bus: dict[str, str],
    carrier_of_bus: dict[str, str],
) -> dict[str, list[MapConversion]]:
    """Links whose ends fold to one location, listed under it.

    Kept when at least one end is a bus of `resolved`, so an electrolysis
    link between an AC site and its H2 twin shows on both carriers' views.
    """
    result: dict[str, list[MapConversion]] = {}
    links = branch_ends[branch_ends["component"] == "Link"]
    for rec in links.to_dict("records"):
        loc0 = loc_of_bus.get(rec["bus0"])
        loc1 = loc_of_bus.get(rec["bus1"])
        if loc0 is None or loc1 is None or loc0 != loc1:
            continue
        from_carrier = carrier_of_bus.get(rec["bus0"], "")
        to_carrier = carrier_of_bus.get(rec["bus1"], "")
        if resolved not in (from_carrier, to_carrier):
            continue
        result.setdefault(loc0, []).append(
            MapConversion(
                name=rec["name"],
                carrier=_clean_str(rec.get("carrier")),
                from_carrier=from_carrier,
                to_carrier=to_carrier,
                capacity=clean_float(rec.get("capacity")),
            )
        )
    return result


def _build_units(
    record_path: Path, served_buses: set[str], loc_of_bus: dict[str, str]
) -> dict[str, list[MapUnitGroup]]:
    """One-port units on a served bus, grouped by location, component and carrier."""
    rows = []
    for component in ONE_PORT_COMPONENTS:
        conns = connection_table(record_path, component)
        if conns is None or conns.empty:
            continue
        attached = conns.loc[conns["role"] == "attached", ["name", "bus"]]
        statics = static_table(record_path, component)
        if statics is None or statics.empty:
            continue
        merged = attached.merge(statics, on="name", how="left")
        merged = merged[merged["bus"].isin(served_buses)]
        if merged.empty:
            continue
        capacity_col = CAPACITY_FIELD[component]
        merged = merged.assign(
            component=component,
            location=merged["bus"].map(loc_of_bus),
            carrier=merged["carrier"] if "carrier" in merged.columns else "",
            capacity=(
                merged[capacity_col]
                if capacity_col and capacity_col in merged.columns
                else float("nan")
            ),
        )
        rows.append(merged[["location", "component", "carrier", "capacity"]])

    if not rows:
        return {}

    combined = pd.concat(rows, ignore_index=True)
    grouped = (
        combined.groupby(["location", "component", "carrier"], dropna=False)
        .agg(count=("component", "size"), capacity=("capacity", "sum"))
        .reset_index()
    )

    result: dict[str, list[MapUnitGroup]] = {}
    for location, group in grouped.groupby("location"):
        items = [
            MapUnitGroup(
                component=str(row.component),
                carrier=str(row.carrier),
                count=int(row.count),
                capacity=(
                    None
                    if CAPACITY_FIELD[row.component] is None
                    else clean_float(row.capacity)
                ),
            )
            for row in group.itertuples()
        ]
        items.sort(key=lambda g: (-g["count"], g["carrier"]))
        result[str(location)] = items
    return result
