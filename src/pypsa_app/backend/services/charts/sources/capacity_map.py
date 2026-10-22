"""The `capacity_map` source: the network on a map, a capacity pie per site.

A site is a place, not a bus: a sector-coupled model keeps a bus per carrier
at one location (`DE0 0`, `DE0 0 gas`, `DE0 0 heat`), so buses sharing their
`location` (or, without one, their coordinates) are one site and one pie.
Lines and links between sites are drawn under the pies, sized by capacity;
a link within a site is a converter and is not.

Coordinates outside lon/lat (projected metres) or at exactly (0, 0) do not
place a bus. With any site placed the map stands on the window's OSM context
(`inputs/osm.py`), anywhere on the globe; with none the network floats on the
card in a layout of its own, its sites named. Only generators and storage
units are sliced: a store's capacity is energy, not power. An unsolved
network draws its installed capacity.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Final, Literal, cast

import pandas as pd

from pypsa_app.backend.schemas.charts import CapacityMapQuery, ChartData, ChartSpec
from pypsa_app.backend.services.charts.aggregate import pair_frame
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.network_map import (
    Branch,
    Site,
    float_layout,
    float_window,
    map_window,
    network_map,
)
from pypsa_app.backend.services.charts.inputs import osm
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.charts.spec import ChartRenderError
from recordstats.errors import ComponentNotFoundError
from recordstats.views import record_sql

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pydantic import BaseModel

    from pypsa_app.backend.services.charts.compilers.polygons import (
        MapContext,
        Window,
    )
    from pypsa_app.backend.services.charts.profile import RecordProfile
    from recordstats.views import RecordSQL
    from recordstats.vocabulary import Metric


# A generator's carrier that is a model's slack, not a plant: pypsa-eur and
# pypsa-earth shed load through generators of carrier `load`.
_SHEDDING = frozenset({"load shedding", "load"})
_SITED = ("Generator", "StorageUnit")
"""The components whose capacity is MW at a bus; a Store is MWh, so not drawn."""
# Coordinates this close are one place (about 10 m).
_DECIMALS = 4
# The rating of a branch: installed (static) and optimised (output) attribute.
_RATINGS: dict[str, tuple[str, str]] = {
    "Line": ("s_nom", "s_nom_opt"),
    "Transformer": ("s_nom", "s_nom_opt"),
    "Link": ("p_nom", "p_nom_opt"),
}


def _plausible(x: float, y: float) -> bool:
    """Whether `(x, y)` reads as lon/lat: finite, in range, not the origin."""
    if not (math.isfinite(x) and math.isfinite(y)) or (x == 0 and y == 0):
        return False
    return abs(x) <= 180 and abs(y) <= 90  # noqa: PLR2004 the lon/lat ranges


def _buses(sql: RecordSQL) -> pd.DataFrame:
    """`name, x, y, location, carrier` of every bus, NaN where the record has
    none."""
    names = ("x", "y", "location", "carrier")
    try:
        view = sql.static("Bus")
    except ComponentNotFoundError:
        return pd.DataFrame(columns=["name", *names])
    columns = sql.static_columns("Bus")
    picks = ", ".join(f"{c}" if c in columns else f"NULL AS {c}" for c in names)
    frame = sql.query(f"SELECT name, {picks} FROM {view}")  # noqa: S608 our own view
    frame["x"] = pd.to_numeric(frame["x"], errors="coerce")
    frame["y"] = pd.to_numeric(frame["y"], errors="coerce")
    return frame


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def sites_of(
    buses: pd.DataFrame,
) -> tuple[dict[str, str], dict[str, tuple[float, float] | None], int]:
    """`bus -> site`, `site -> (lon, lat)` (None when unplaced), and how many
    buses carry coordinates that are no lon/lat (projected, out of range).

    Buses sharing a `location`, or placed at one point (rounded to about
    10 m), are one site: a sector-coupled model keeps a bus per carrier at a
    place, and one place may carry two location names. A site is named by its
    most common location, else its first bus; it stands where the bus of
    that name stands, else at its placed buses' mean.
    """
    placed: dict[str, tuple[float, float]] = {}
    foreign = 0
    names = [str(n) for n in buses["name"]]
    for name, x, y in zip(names, buses["x"], buses["y"], strict=True):
        if _plausible(float(x), float(y)):
            placed[name] = (float(x), float(y))
        elif math.isfinite(float(x)) and math.isfinite(float(y)) and (x, y) != (0, 0):
            foreign += 1
    locations = {n: _text(loc) for n, loc in zip(names, buses["location"], strict=True)}
    parent = {n: n for n in names}

    def root(n: str) -> str:
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n

    def join(a: str, b: str) -> None:
        ra, rb = root(a), root(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    first: dict[object, str] = {}
    for name in sorted(names):
        keys: list[object] = []
        if locations[name] is not None:
            keys.append(("location", locations[name]))
        if name in placed:
            x, y = placed[name]
            keys.append(("point", round(x, _DECIMALS), round(y, _DECIMALS)))
        for key in keys:
            if key in first:
                join(first[key], name)
            else:
                first[key] = name
    members: dict[str, list[str]] = {}
    for name in sorted(names):
        members.setdefault(root(name), []).append(name)
    site_of: dict[str, str] = {}
    position: dict[str, tuple[float, float] | None] = {}
    for group in members.values():
        tags = [t for b in group if (t := locations[b]) is not None]
        site = max(sorted(set(tags)), key=tags.count) if tags else group[0]
        for bus in group:
            site_of[bus] = site
        points = [placed[b] for b in group if b in placed]
        position[site] = placed.get(site) or (
            (
                sum(p[0] for p in points) / len(points),
                sum(p[1] for p in points) / len(points),
            )
            if points
            else None
        )
    return site_of, position, foreign


def _branches(
    sql: RecordSQL,
    site_of: dict[str, str],
    *,
    optimised: bool,
    power: set[str] | None = None,
) -> list[Branch]:
    """Lines (and transformers) and links between two different sites, summed
    per site pair and kind; a link within one site converts and is left out,
    and with `power` (the power buses of a sector-coupled model) so is a link
    not between two of them: a pipeline is another sector's. A branch's ends
    are its first two ports; its rating the optimised one when `optimised` and
    the record has it, else the installed one."""
    sums: dict[tuple[str, str, str], float] = {}
    for component, (nom, opt) in _RATINGS.items():
        if component not in sql.components or component not in sql.connections:
            continue
        if nom not in sql.static_columns(component):
            continue
        conn = sql.connections_of(component)
        rating = f"s.{nom}"
        if optimised:
            best = f"SELECT MAX(o.value) FROM {sql.output(opt)} o WHERE o.name = s.name"  # noqa: S608
            rating = f"COALESCE(({best}), s.{nom})"
        rows = sql.query(
            f"SELECT a.bus AS bus0, b.bus AS bus1, {rating} AS r "  # noqa: S608 our own views
            f"FROM {sql.static(component)} s "
            f"JOIN {conn} a ON a.name = s.name AND a.order_key = 0 "
            f"JOIN {conn} b ON b.name = s.name AND b.order_key = 1"
        )
        kind = "link" if component == "Link" else "line"
        for bus0, bus1, r in rows.itertuples(index=False):
            a, b = site_of.get(str(bus0)), site_of.get(str(bus1))
            if a is None or b is None or a == b:
                continue
            if (
                power is not None
                and kind == "link"
                and not {str(bus0), str(bus1)} <= power
            ):
                continue
            low, high = sorted((a, b))
            value = float(r) if r is not None and math.isfinite(float(r)) else 0.0
            key = (kind, low, high)
            sums[key] = sums.get(key, 0.0) + max(value, 0.0)
    # an unbuilt candidate is no branch, unless nothing is built: then the
    # topology is all there is to draw
    built = any(value > 0 for value in sums.values())
    return [
        Branch(cast("Literal['line', 'link']", kind), a, b, value)
        for (kind, a, b), value in sorted(sums.items())
        if value > 0 or not built
    ]


def power_buses(buses: pd.DataFrame, profile: RecordProfile) -> set[str] | None:
    """The power buses of a model of several sectors, None for a model of
    one sector (or none with power): its every bus is power enough."""
    sector = {
        str(n): profile.bus_sector(str(c))
        for n, c in zip(buses["name"], buses["carrier"], strict=True)
    }
    power = {b for b, s in sector.items() if s == "Power"}
    if len(set(sector.values())) < 2 or not power:  # noqa: PLR2004
        return None
    return power


def _power_sites(
    frame: pd.DataFrame,
    power: set[str],
    site_of: dict[str, str],
    position: dict[str, tuple[float, float] | None],
    notes: list[str],
) -> tuple[pd.DataFrame, dict[str, tuple[float, float] | None]]:
    """The capacity of the power buses only (a gas or biomass bus' supply is
    fuel, not plant), and, with power at two sites or more, no site without a
    power bus (a copperplate hub such as pypsa-eur's EU, parked at one
    point, is no place)."""
    kept = frame[frame["bus"].astype(str).isin(power)]
    if len(kept) < len(frame):
        notes.append(
            "the pies show the power sector's capacity: fuel supply on the "
            "other sectors' buses is left out"
        )
    powered = {site_of[b] for b in power}
    if len(powered) < 2:  # noqa: PLR2004 one place: nothing is a hub
        return kept, position
    hubs = [s for s in position if s not in powered]
    if hubs:
        notes.append(
            f"{len(hubs)} site(s) without a power bus (hubs such as "
            f"{sorted(hubs)[0]}) are not drawn"
        )
    return kept, {s: p for s, p in position.items() if s in powered}


def _stores_left_out(
    records: Sequence[Path], network_ids: Sequence[str], metric: Metric
) -> int:
    """How many stores have positive capacity (and so are not drawn)."""
    frame, _unit = pair_frame(
        metric,
        ("name", "carrier"),
        records,
        network_ids,
        components=("Store",),
        allow_empty=True,
    )
    return int((frame["value"] > 0).sum())


class CapacityMapSource:
    """Capacity of one network as pies on a map."""

    name: Final = "capacity_map"
    description = (
        "Capacity of one network as a pie per site on a map, sliced by "
        "carrier, with its lines and links between sites. Buses at one "
        "location are one site. Anywhere on the globe; a network without "
        "coordinates is laid out on its own. metric picks optimal or installed "
        "capacity (an unsolved network draws installed), carrier keeps some "
        "carriers."
    )
    query_model = CapacityMapQuery

    def render(
        self,
        form: str,
        query: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],
        *,
        facet: str | None = None,  # noqa: ARG002
    ) -> ChartSpec:
        """Read the sites, their capacity and the branches; place; compile."""
        params = cast("CapacityMapQuery", query)  # parse_definition validated it
        notes: list[str] = []
        metric: Metric = params.metric
        profile = record_profile(records[0])
        solved = profile.solved
        if metric == "optimal_capacity" and not solved:
            metric = "installed_capacity"
            notes.append("the network is not solved: installed capacity is drawn")
        frame, unit = pair_frame(
            metric,
            ("bus", "carrier"),
            records,
            network_ids,
            components=_SITED,
            allow_empty=True,
        )
        frame = frame[frame["value"] > 0]
        shed = (
            frame["carrier"]
            .astype(str)
            .str.lower()
            .str.replace(r"[-_]", " ", regex=True)
        )
        if shed.isin(_SHEDDING).any():
            frame = frame[~shed.isin(_SHEDDING)]
            notes.append("load shedding is a model's slack, not capacity: not drawn")
        if params.carrier is not None:
            frame = frame[frame["carrier"].isin(params.carrier)]
            if frame.empty:
                msg = "no capacity to draw for this carrier selection; check the names"
                raise ChartRenderError(msg)
        with record_sql(records[0]) as sql:
            buses = _buses(sql)
            if buses.empty:
                msg = "the network has no buses; nothing to draw"
                raise ChartRenderError(msg)
            site_of, position, foreign = sites_of(buses)
            floating = all(p is None for p in position.values())
            # without geography every bus is structure; on a map a sector
            # model draws its power system
            power = None if floating else power_buses(buses, profile)
            branches = _branches(
                sql,
                site_of,
                optimised=solved and metric == "optimal_capacity",
                power=power,
            )
        if power is not None:
            frame, position = _power_sites(frame, power, site_of, position, notes)
        capacity: dict[str, dict[str, float]] = {}
        for bus, carrier, value in zip(
            frame["bus"], frame["carrier"], frame["value"], strict=True
        ):
            site = site_of.get(str(bus), str(bus))
            per = capacity.setdefault(site, {})
            per[str(carrier)] = per.get(str(carrier), 0.0) + float(value)
        if floating:
            layout = float_layout(sorted(position), branches)
            position = {s: layout[s] for s in position}
        sites = [
            Site(name, *point, capacity.get(name, {}))
            for name, point in sorted(position.items())
            if point is not None
        ]
        notes.extend(_notes(position, capacity, foreign, floating=floating))
        stores = _stores_left_out(records, network_ids, metric)
        if stores:
            notes.append(
                f"{stores} store(s) left out: store capacity is energy (MWh), "
                "the pies are power (MW)"
            )
        window, context = _ground(sites, floating=floating, notes=notes)
        drawn, maps = network_map(
            sites, branches, unit, window=window, context=context, floating=floating
        )
        names = {c for s in sites for c in s.capacity}
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            maps=maps,
            unit=unit,
            notes=notes,
            carriers=carrier_styles(records, names),
            data=ChartData(
                columns=["site", "carrier", "value"],
                rows=[
                    [s.name, carrier, value]
                    for s in sites
                    for carrier, value in s.capacity.items()
                ],
            ),
        )


def _notes(
    position: dict[str, tuple[float, float] | None],
    capacity: dict[str, dict[str, float]],
    foreign: int,
    *,
    floating: bool,
) -> list[str]:
    """What the map leaves out or reads differently, in a line each."""
    notes: list[str] = []
    unplaced = [s for s, p in position.items() if p is None and capacity.get(s)]
    if unplaced and not floating:
        notes.append(
            f"{len(unplaced)} site(s) with capacity have no coordinates and are "
            "not on the map"
        )
    if foreign:
        notes.append(
            f"{foreign} bus(es) carry coordinates that are no longitude and "
            "latitude (projected?) and are not placed"
        )
    if not capacity:
        notes.append(
            "no generator or storage unit has capacity: the sites and their "
            "lines and links are drawn alone"
        )
    if floating:
        notes.append(
            "the network has no coordinates: its sites are laid out by their "
            "connections, not by geography"
        )
    return notes


def _ground(
    sites: list[Site], *, floating: bool, notes: list[str]
) -> tuple[Window, MapContext | None]:
    """The window the sites stand in and, on a map, its OSM context (noting
    a tile server that could not be reached)."""
    points = [(s.lon, s.lat) for s in sites]
    if floating:
        return float_window(points), None
    window = map_window(points)
    store = osm.default_store()
    if store is None:
        return window, None
    context = osm.context_for(window, store)
    if context is None:
        notes.append(osm.OFFLINE_NOTE)
    return window, context


SOURCE = CapacityMapSource()
