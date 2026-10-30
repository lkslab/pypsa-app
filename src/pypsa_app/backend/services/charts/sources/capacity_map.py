"""The `capacity_map` source: the network on a map, a capacity pie per site.

A site is a place, not a bus: a sector-coupled model keeps a bus per carrier
at one location (`DE0 0`, `DE0 0 gas`, `DE0 0 heat`), so buses sharing their
`location` (or, without one, their coordinates) are one site and one pie.
Lines and links between sites are drawn under the pies, sized by capacity;
a link within a site is a converter and is not. A site without a power bus
while power stands at two sites or more is a hub, not a place (pypsa-eur's
`EU`, parked off Brittany, holds the model-wide fuel and carbon balances):
no pie, no branch to it, in every reading.

Coordinates outside lon/lat (projected metres) or at exactly (0, 0) do not
place a bus. With any site placed the map stands on the window's OSM context
(`inputs/osm.py`), anywhere on the globe; with none the network floats on the
card in a layout of its own, its sites named. A store's capacity is energy,
not power, so stores are never sliced. An unsolved network draws its
installed capacity.

Which capacity a pie holds is the query's `sector`: unset, a sector-coupled
model draws its power sector (generators and storage units on the power
buses; the fuel on a gas or biomass bus is supply, not plant) and a model of
one sector everything; a list of sectors (or `all`) draws every sector named,
the converters within a site (heat pumps, boilers, electrolysers, the
industry heat links) or between a site and a hub (Fischer-Tropsch, direct
air capture, an oil boiler) sliced at their input rating in the site's pie
beside the generators and storage units, and the pipelines of those sectors
drawn between sites.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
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
from pypsa_app.backend.services.charts.sectors import SECTOR_OPTIONS
from pypsa_app.backend.services.charts.spec import ChartRenderError
from recordstats.errors import ComponentNotFoundError
from recordstats.views import record_sql

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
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
ALL_SECTORS = "all"
"""The `sector` entry that asks for every sector."""
# The sectors whose generators are supply balances (a biomass potential, a
# gas or oil supply, a CO2 vent), not plant, when every sector is asked for.
_BALANCE_SECTORS = frozenset({"Fuels", "Carbon"})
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


def _ends(
    sql: RecordSQL, component: str, *, optimised: bool, expanded: bool = False
) -> pd.DataFrame | None:
    """`bus0, bus1, carrier, r, free` of every two-ended member of
    `component`: its rating the optimised one when `optimised` and the record
    has it, else the installed one; with `expanded`, the optimised rating
    less the installed; `free` when it costs nothing to build and may grow
    without bound (a link that is accounting, not plant: a delivery to a
    load, a vent, a process booking). None when the record has no such
    component."""
    if component not in sql.components or component not in sql.connections:
        return None
    nom, opt = _RATINGS[component]
    if nom not in sql.static_columns(component):
        return None
    conn = sql.connections_of(component)
    rating = f"s.{nom}"
    if optimised:
        best = f"SELECT MAX(o.value) FROM {sql.output(opt)} o WHERE o.name = s.name"  # noqa: S608
        rating = f"COALESCE(({best}), s.{nom})"
        if expanded:
            rating = f"({rating} - s.{nom})"
    elif expanded:
        rating = "0.0"
    columns = sql.static_columns(component)
    carrier = "s.carrier" if "carrier" in columns else "NULL"
    extendable = f"{nom}_extendable"
    free = (
        f"(COALESCE(s.capital_cost, 0) = 0 AND CAST(s.{extendable} AS BOOLEAN))"
        if {"capital_cost", extendable} <= set(columns)
        else "FALSE"
    )
    return sql.query(
        f"SELECT a.bus AS bus0, b.bus AS bus1, {carrier} AS carrier, {rating} AS r, "  # noqa: S608 our own views
        f"{free} AS free "
        f"FROM {sql.static(component)} s "
        f"JOIN {conn} a ON a.name = s.name AND a.order_key = 0 "
        f"JOIN {conn} b ON b.name = s.name AND b.order_key = 1"
    )


def _branches(
    sql: RecordSQL,
    site_of: dict[str, str],
    *,
    optimised: bool,
    power: set[str] | None = None,
    wanted: Callable[[str], bool] | None = None,
) -> list[Branch]:
    """Lines (and transformers) and links between two different sites, summed
    per site pair and kind; a link within one site converts and is left out,
    and so is a link `wanted` refuses by its carrier (the sectors asked for)
    or, without `wanted`, one not between two `power` buses (the power buses
    of a sector-coupled model): a pipeline is another sector's. A branch's
    ends are its first two ports; its rating the optimised one when
    `optimised` and the record has it, else the installed one."""
    sums: dict[tuple[str, str, str], float] = {}
    for component in _RATINGS:
        rows = _ends(sql, component, optimised=optimised)
        if rows is None:
            continue
        kind = "link" if component == "Link" else "line"
        for bus0, bus1, carrier, r, _free in rows.itertuples(index=False):
            a, b = site_of.get(str(bus0)), site_of.get(str(bus1))
            if a is None or b is None or a == b:
                continue
            if kind == "link" and wanted is not None:
                if not wanted(str(carrier)):
                    continue
            elif (
                kind == "link"
                and power is not None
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


def _converters(
    sql: RecordSQL,
    site_of: dict[str, str],
    *,
    optimised: bool,
    expanded: bool,
    converts: Callable[[str, str], bool],
) -> pd.DataFrame:
    """`bus, carrier, value` of every link whose first two ports are at one
    site, or one at a site and the other at no site (a hub `site_of` lacks),
    and that `converts` between its two buses (a heat pump, a boiler, an
    electrolyser, a CHP; a Fischer-Tropsch plant feeding the model-wide oil
    bus), its capacity the rating at its input, the first port, and its bus
    the sited end. A link `converts` refuses (fed from a mass bus, or wiring
    within one sector: a distribution grid, a fuel upgrade) is a balance,
    not a plant, and so is one free to build without bound (a delivery of
    oil to a load, a vent to the atmosphere, a process booking)."""
    rows = _ends(sql, "Link", optimised=optimised, expanded=expanded)
    if rows is None or rows.empty:
        return pd.DataFrame(columns=["bus", "carrier", "value"])
    sites0 = rows["bus0"].astype(str).map(site_of)
    sites1 = rows["bus1"].astype(str).map(site_of)
    kept = [
        converts(str(a), str(b))
        for a, b in zip(rows["bus0"], rows["bus1"], strict=True)
    ]
    at_one = (sites0 == sites1) | sites0.isna() | sites1.isna()
    plant = pd.Series(kept, rows.index) & ~rows["free"].fillna(value=False).astype(bool)
    within = rows[at_one & (sites0.notna() | sites1.notna()) & plant]
    sited = (
        within["bus0"]
        .astype(str)
        .where(sites0[within.index].notna(), within["bus1"].astype(str))
    )
    value = pd.to_numeric(within["r"], errors="coerce").fillna(0.0)
    return pd.DataFrame(
        {
            "bus": sited,
            "carrier": within["carrier"].astype(str),
            "value": value.to_numpy(),
        }
    )


def sectors_asked(sector: Sequence[str] | None) -> set[str] | None:
    """The sectors the query draws, None for the default reading (the power
    sector of a sector-coupled model) and the empty set for every sector;
    a name outside the sector vocabulary is refused."""
    if sector is None:
        return None
    if any(s.strip().lower() == ALL_SECTORS for s in sector):
        return set()
    by_lower = {s.lower(): s for s in SECTOR_OPTIONS}
    asked: set[str] = set()
    for name in sector:
        known = by_lower.get(name.strip().lower())
        if known is None:
            msg = (
                f"no sector {name!r}; the sectors are "
                + ", ".join(SECTOR_OPTIONS)
                + f" (or {ALL_SECTORS})"
            )
            raise ChartRenderError(msg)
        asked.add(known)
    return asked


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


def _power_rows(frame: pd.DataFrame, power: set[str], notes: list[str]) -> pd.DataFrame:
    """The capacity of the power buses only (a gas or biomass bus' supply is
    fuel, not plant)."""
    kept = frame[frame["bus"].astype(str).isin(power)]
    if len(kept) < len(frame):
        notes.append(
            "the pies show the power sector's capacity: fuel supply on the "
            "other sectors' buses is left out"
        )
    return kept


def hub_sites(site_of: dict[str, str], power: set[str] | None) -> set[str]:
    """The sites without a power bus while power stands at two sites or
    more: a copperplate hub such as pypsa-eur's `EU`, parked at one point,
    is no place. Empty for a model of one sector, or of one place."""
    if power is None:
        return set()
    powered = {site_of[b] for b in power if b in site_of}
    if len(powered) < 2:  # noqa: PLR2004 one place: nothing is a hub
        return set()
    return set(site_of.values()) - powered


def _sector_rows(
    frame: pd.DataFrame,
    asked: set[str],
    sector_of: Callable[[str, str | None], str],
    notes: list[str],
) -> pd.DataFrame:
    """The rows of the sectors asked for (every row for the empty set), with
    a note on what the pies hold; a converter is rated at its input."""
    if asked:
        sectors = [
            sector_of(str(c), str(b))
            for c, b in zip(frame["carrier"], frame["bus"], strict=True)
        ]
        frame = frame[[s in asked for s in sectors]]
        notes.append(
            "the pies show the "
            + ", ".join(sorted(asked))
            + " sector(s): generators, storage units and the converters at a "
            "site, a converter rated at its input"
        )
    else:
        notes.append(
            "the pies show every sector: generators, storage units and the "
            "converters at a site (heat pumps, boilers, electrolysers), a "
            "converter rated at its input; fuel and CO2 balances (biomass and "
            "gas supply, vents), wiring within a sector and free unbounded "
            "links (deliveries to a load, vents) are not plant"
        )
    return frame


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


@dataclass(frozen=True)
class Survey:
    """What one record's buses and branches say about its sites."""

    site_of: dict[str, str]
    position: dict[str, tuple[float, float] | None]
    foreign: int
    floating: bool
    power: set[str] | None
    hubs: set[str]
    """The sites that are no place (no pie, no branch), by name."""
    branches: list[Branch]
    converters: pd.DataFrame | None
    sector_of: Callable[[str, str | None], str]
    plant_bus: Callable[[str], bool]
    """Whether a bus's generators and storage units are plant (every sector
    asked for) rather than a fuel or carbon balance."""


def _survey(
    record: Path,
    profile: RecordProfile,
    *,
    asked: set[str] | None,
    optimised: bool,
    expanded: bool,
) -> Survey:
    """Read the sites, the branches between them and, with sectors asked
    for, the converters within them."""
    with record_sql(record) as sql:
        buses = _buses(sql)
        if buses.empty:
            msg = "the network has no buses; nothing to draw"
            raise ChartRenderError(msg)
        site_of, position, foreign = sites_of(buses)
        floating = all(p is None for p in position.values())
        # without geography every bus is structure; on a map a sector model
        # draws its power system unless sectors are asked for, and a hub
        # without power is no place in any reading
        powered = None if floating else power_buses(buses, profile)
        hubs = hub_sites(site_of, powered)
        site_of = {b: s for b, s in site_of.items() if s not in hubs}
        position = {s: p for s, p in position.items() if s not in hubs}
        power = None if asked is not None else powered
        bus_carrier = {
            str(n): str(c) for n, c in zip(buses["name"], buses["carrier"], strict=True)
        }

        def sector_of(carrier: str, bus: str | None = None) -> str:
            return profile.carrier_sector(
                carrier, bus_carrier.get(bus) if bus is not None else None
            )

        def wanted(carrier: str) -> bool:
            return asked is not None and (not asked or sector_of(carrier) in asked)

        branches = _branches(
            sql,
            site_of,
            optimised=optimised,
            power=power,
            wanted=wanted if asked is not None else None,
        )
        mass = {b.name for b in profile.bus_carriers if b.mass}

        def bus_sector(bus: str) -> str:
            return profile.bus_sector(bus_carrier.get(bus) or "")

        def converts(bus0: str, bus1: str) -> bool:
            if bus_carrier.get(bus0) in mass:
                return False
            return bus_sector(bus0) != bus_sector(bus1)

        def plant_bus(bus: str) -> bool:
            """A bus whose generators are plant: energy, and no fuel or
            carbon balance (a biomass potential, a gas supply, a CO2 vent)."""
            carrier = bus_carrier.get(bus)
            return carrier not in mass and bus_sector(bus) not in _BALANCE_SECTORS

        converters = (
            _converters(
                sql,
                site_of,
                optimised=optimised,
                expanded=expanded,
                converts=converts,
            )
            if asked is not None
            else None
        )
    return Survey(
        site_of,
        position,
        foreign,
        floating,
        power,
        hubs,
        branches,
        converters,
        sector_of,
        plant_bus,
    )


class CapacityMapSource:
    """Capacity of one network as pies on a map."""

    name: Final = "capacity_map"
    description = (
        "Capacity of one network as a pie per site on a map, sliced by "
        "carrier, with its lines and links between sites. Buses at one "
        "location are one site. Anywhere on the globe; a network without "
        "coordinates is laid out on its own. metric picks optimal, installed "
        "or expanded capacity (an unsolved network draws installed), carrier "
        "keeps some carriers, sector draws the sectors named (Power, Heat, "
        "Industry, Hydrogen, ...; all for every one) with their converters and "
        "pipelines; unset, a sector-coupled model draws its power sector."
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
        asked = sectors_asked(params.sector)
        profile = record_profile(records[0])
        solved = profile.solved
        if metric != "installed_capacity" and not solved:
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
        frame = frame[frame["value"].notna() & (frame["value"] > 0)]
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
        optimised = solved and metric != "installed_capacity"
        survey = _survey(
            records[0],
            profile,
            asked=asked,
            optimised=optimised,
            expanded=metric == "expanded_capacity",
        )
        site_of, position, power = survey.site_of, survey.position, survey.power
        floating, branches = survey.floating, survey.branches
        sector_of = survey.sector_of
        if survey.converters is not None:
            # every sector asked: the plants, not the fuel and carbon balances
            frame = frame[frame["bus"].astype(str).map(survey.plant_bus)]
            converters = survey.converters
            frame = pd.concat(
                [frame, converters[converters["value"] > 0]], ignore_index=True
            )
        if power is not None:
            frame = _power_rows(frame, power, notes)
        frame = frame[frame["bus"].astype(str).isin(site_of)]  # no hub's rows
        if asked is not None:
            frame = _sector_rows(frame, asked, sector_of, notes)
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
        notes.extend(
            _notes(
                position, capacity, survey.foreign, floating=floating, hubs=survey.hubs
            )
        )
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
    hubs: set[str],
) -> list[str]:
    """What the map leaves out or reads differently, in a line each."""
    notes: list[str] = []
    if hubs:
        notes.append(
            f"{len(hubs)} site(s) without a power bus (hubs such as "
            f"{sorted(hubs)[0]}) are not drawn"
        )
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
