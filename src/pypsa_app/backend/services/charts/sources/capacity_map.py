"""The `capacity_map` source: capacity by carrier as a pie at every bus.

Draws the map's engine query (`statistic_query` on the `bus` target) for one bus
carrier, branch components dropped, at the places `RecordReader.bus_locations`
gives. Buses without valid coordinates are not drawn, and `(0, 0)` is a place.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Final

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    CapacityMapChart,
    ChartLint,
    ChartPayload,
    GeoData,
    GeoPie,
    PieSlice,
)
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.lint import geo_lint
from pypsa_app.backend.services.charts.titles import default_title
from pypsa_app.backend.services.map.carriers import resolve_bus_carrier
from pypsa_app.backend.services.map.catalog import BRANCH_COMPONENTS, statistic_query
from recordstats import open_record

if TYPE_CHECKING:
    from pypsa_app.backend.services.charts.bind import Bound


def _pie(bus: str, lon: float, lat: float, capacity: dict[str, float]) -> GeoPie | None:
    """The pie of `capacity` at a bus, None when no slice is positive."""
    slices = [
        PieSlice(carrier=carrier, value=value)
        for carrier, value in capacity.items()
        if math.isfinite(value) and value > 0
    ]
    if not slices:
        return None
    return GeoPie(bus=bus, lon=lon, lat=lat, slices=slices)


class CapacityMapSource:
    """Capacity of one network as pies on a map."""

    name: Final = "capacity_map"
    binds: Final = "records"

    def render(self, definition: CapacityMapChart, bound: Bound) -> ChartPayload:
        """Compute the capacity by (bus, carrier), place the buses, slice the pies."""
        records = list(bound.locals.values())
        params = definition.query
        with open_record(records[0]) as reader:
            reader.require_flat()
            names = reader.carriers()
            if not names:
                msg = "the network has no buses to place"
                raise UnprocessableError(msg)
            if params.bus_carrier is not None and params.bus_carrier not in names:
                msg = (
                    f"no bus carries {params.bus_carrier!r}; the bus carriers "
                    f"are {', '.join(names)}"
                )
                raise UnprocessableError(msg)
            resolved = resolve_bus_carrier(names, params.bus_carrier)
            result = reader.statistics(
                statistic_query(
                    params.metric,
                    "bus",
                    resolved,
                    is_datetime=reader.snapshot_is_timestamp,
                )
            )
            located = reader.bus_locations()
        unit = result.unit
        frame = result.frame
        frame = frame[~frame["component"].isin(BRANCH_COMPONENTS)]
        frame = frame[frame["value"] > 0]
        if frame.empty and params.metric == "optimal_capacity":
            msg = (
                "no optimal capacity to draw: the network looks unsolved, so "
                "use metric installed_capacity instead"
            )
            raise UnprocessableError(msg)
        if params.carrier is not None:
            frame = frame[frame["carrier"].isin(params.carrier)]
        if frame.empty:
            hint = (
                "check the carrier names"
                if params.metric == "installed_capacity"
                else "check the carrier names, or use metric installed_capacity"
            )
            msg = (
                f"no capacity to draw for this bus carrier, metric and carrier "
                f"selection; {hint}"
            )
            raise UnprocessableError(msg)
        placed = located[located["x"].notna()]
        places = {
            str(name): (float(x), float(y))
            for name, x, y in zip(placed["name"], placed["x"], placed["y"], strict=True)
        }
        per_bus: dict[str, dict[str, float]] = {}
        for bus, carrier, value in zip(
            frame["bus"], frame["carrier"], frame["value"], strict=True
        ):
            mix = per_bus.setdefault(str(bus), {})
            mix[str(carrier)] = mix.get(str(carrier), 0.0) + float(value)
        dropped = [bus for bus in per_bus if bus not in places]
        pies = [
            pie
            for bus, capacity in per_bus.items()
            if bus in places and (pie := _pie(bus, *places[bus], capacity)) is not None
        ]
        if not pies:
            msg = "no bus carrying capacity has coordinates, so there is no map to draw"
            raise UnprocessableError(msg)
        notes = (
            [f"{len(dropped)} bus(es) without valid coordinates are not on the map"]
            if dropped
            else []
        )
        slices = {s.carrier for pie in pies for s in pie.slices}
        return ChartPayload(
            data=GeoData(pies=pies),
            unit=unit,
            notes=notes,
            carriers=carrier_styles(records, slices),
        )

    def title(self, definition: CapacityMapChart) -> str:
        """The generic subject and form title."""
        return default_title(definition)

    def lint(self, definition: CapacityMapChart, payload: ChartPayload) -> ChartLint:  # noqa: ARG002
        """What the payload draws, counted as its kind."""
        return geo_lint(payload)

    def check(self, definition: CapacityMapChart) -> None:
        """No rule beyond the variant's own."""


SOURCE = CapacityMapSource()
