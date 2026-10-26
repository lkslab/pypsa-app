"""The `price_map` source: a network's electricity price per site on a map.

A site is a place, as on the capacity map (`capacity_map.sites_of`): the
buses sharing a location. Its price is pypsa's `prices` of its buses of the
priced bus carrier (the electricity one unless the query names another),
load-weighted over the snapshots and averaged over the site's buses. Each
site gets a region drawn around it (`compilers/price_map.py`), filled by its
price band over the window's OSM context. A map of one priced site compares
nothing and is refused, as is a network without coordinates or with several
periods.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Final, cast

from pypsa_app.backend.schemas.charts import ChartData, ChartSpec, PriceMapQuery
from pypsa_app.backend.services.charts.compilers.price_map import (
    PricedSite,
    price_map,
    regions_window,
)
from pypsa_app.backend.services.charts.currency import priced
from pypsa_app.backend.services.charts.inputs import osm
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.charts.sources.capacity_map import (
    _buses,
    sites_of,
)
from pypsa_app.backend.services.charts.spec import ChartRenderError
from recordstats.engine import compute_statistics
from recordstats.query import StatisticsFilters, StatisticsQuery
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

NOT_SOLVED: Final = "prices need a solved network"
ONE_SITE: Final = (
    "the network prices one place only: a map compares nothing; "
    "the price duration curve shows its price over time"
)
NO_PLACES: Final = "the network's buses have no coordinates: there is no map to draw"
PERIODS: Final = "the network has several periods: a price map draws one"
NO_BUS_CARRIER: Final = "the network has no electricity bus carrier to price"


def priced_bus_carrier(profile: RecordProfile) -> str | None:
    """The bus carrier a price map prices by default: the electricity one."""
    # imported here: the catalogue reads the sources' helpers
    from pypsa_app.backend.services.charts.catalogue import (  # noqa: PLC0415
        electricity_bus_carrier,
    )

    elec = electricity_bus_carrier(profile)
    return None if elec is None else elec.name


def _bus_prices(
    records: Sequence[Path], network_ids: Sequence[str], bus_carrier: str
) -> tuple[dict[str, float], str | None]:
    """Each bus' load-weighted mean price, and the unit."""
    query = StatisticsQuery(
        metric="prices",
        networks=list(network_ids),
        groupby=["name"],
        groupby_time="mean",
        filters=StatisticsFilters(bus_carrier=bus_carrier),
    )
    result = compute_statistics(query, list(records))
    frame = result.frame
    if "period" in frame.columns and frame["period"].nunique() > 1:
        raise ChartRenderError(PERIODS)
    prices = {
        str(name): float(value)
        for name, value in zip(frame["name"], frame["value"], strict=True)
        if value is not None and math.isfinite(float(value))
    }
    return prices, result.unit


class PriceMapSource:
    """Electricity price of one network as regions on a map."""

    name: Final = "price_map"
    description = (
        "Electricity price of one network on a map: a region around each site "
        "filled by its load-weighted mean price over the OSM context. "
        "Anywhere on the globe; needs a solved network with coordinates "
        "and at least two priced places. bus_carrier prices another carrier."
    )
    query_model = PriceMapQuery

    def render(
        self,
        form: str,
        query: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],
        *,
        facet: str | None = None,  # noqa: ARG002
    ) -> ChartSpec:
        """Price the buses, gather them into sites, draw the regions."""
        params = cast("PriceMapQuery", query)  # parse_definition validated it
        profile = record_profile(records[0])
        if not profile.solved:
            raise ChartRenderError(NOT_SOLVED)
        if profile.multi_period:
            raise ChartRenderError(PERIODS)
        bus_carrier = params.bus_carrier or priced_bus_carrier(profile)
        if bus_carrier is None:
            raise ChartRenderError(NO_BUS_CARRIER)
        prices, unit = _bus_prices(records, network_ids, bus_carrier)
        unit = priced(unit, records)
        with record_sql(records[0]) as sql:
            buses = _buses(sql)
            site_of, position, _foreign = sites_of(buses)
        if all(p is None for p in position.values()):
            raise ChartRenderError(NO_PLACES)
        per_site: dict[str, list[float]] = {}
        for bus, price in prices.items():
            site = site_of.get(bus)
            if site is not None and position.get(site) is not None:
                per_site.setdefault(site, []).append(price)
        sites = [
            PricedSite(name, lon, lat, sum(values) / len(values))
            for name, values in sorted(per_site.items())
            if (point := position[name]) is not None
            for lon, lat in [point]
        ]
        if len(sites) < 2:  # noqa: PLR2004 a map compares two places at least
            raise ChartRenderError(ONE_SITE)
        notes: list[str] = []
        unplaced = sum(
            1 for bus in prices if position.get(site_of.get(bus, "")) is None
        )
        if unplaced:
            notes.append(
                f"{unplaced} priced bus(es) have no coordinates and are left out"
            )
        window = regions_window(sites)
        context = _context(window, notes)
        drawn, maps, unshaped = price_map(sites, unit, window=window, context=context)
        values = [s.price for s in sites if s.price is not None]
        notes.append(
            f"{len(sites)} places, {bus_carrier}: {min(values):,.1f} to "
            f"{max(values):,.1f}{f' {unit}' if unit else ''}, load-weighted means"
        )
        notes.append(
            "regions are drawn around the buses on land, not the model's own shapes"
        )
        if unshaped:
            notes.append(f"{unshaped} place(s) found no land to draw a region on")
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            maps=maps,
            unit=unit,
            notes=[*notes, *drawn.notes],
            data=ChartData(
                columns=["site", "lon", "lat", "price"],
                rows=[[s.name, s.lon, s.lat, s.price] for s in sites],
            ),
        )


def _context(window: Window, notes: list[str]) -> MapContext | None:
    """The window's OSM context, its cities named at every scale (the regions
    are translucent: the land under them reads), noting a tile server that
    could not be reached."""
    store = osm.default_store()
    if store is None:
        return None
    context = osm.context_for(window, store, labelled=True)
    if context is None:
        notes.append(osm.OFFLINE_NOTE)
    return context


SOURCE = PriceMapSource()
