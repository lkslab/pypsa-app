"""The `capacity_map` source: capacity by carrier as a pie at every bus.

Draws the map's engine query (`statistic_query` on the `bus` target) for one bus
carrier, branch components dropped, at the places `RecordReader.bus_locations`
gives. Buses without valid coordinates are not drawn, and `(0, 0)` is a place.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, cast

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import CapacityMapQuery, ChartData, ChartSpec
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.geo import BASEMAP, BusPie, geo_pies
from pypsa_app.backend.services.map.carriers import resolve_bus_carrier
from pypsa_app.backend.services.map.catalog import BRANCH_COMPONENTS, statistic_query
from recordstats import open_record

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pydantic import BaseModel


class CapacityMapSource:
    """Capacity of one network as pies on a map."""

    name: Final = "capacity_map"
    description = (
        "Capacity of one network as a pie per bus on a map of Europe, sliced "
        "by carrier. metric picks optimal or installed capacity, carrier "
        "keeps some carriers, bus_carrier picks which buses get pies (AC by "
        "default). Buses without valid coordinates are not drawn."
    )
    query_model = CapacityMapQuery

    def render(
        self,
        form: str,
        query: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],  # noqa: ARG002
        *,
        facet: str | None = None,  # noqa: ARG002
    ) -> ChartSpec:
        """Compute the capacity by (bus, carrier), place the buses, compile."""
        params = cast("CapacityMapQuery", query)  # parse_definition validated it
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
            BusPie(bus, *places[bus], capacity)
            for bus, capacity in per_bus.items()
            if bus in places
        ]
        if not pies:
            msg = "no bus carrying capacity has coordinates, so there is no map to draw"
            raise UnprocessableError(msg)
        drawn, basemap = geo_pies(pies, unit)
        notes = (
            [f"{len(dropped)} bus(es) without valid coordinates are not on the map"]
            if dropped
            else []
        )
        slices = {c for pie in pies for c in pie.capacity}
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            maps={BASEMAP: basemap},
            unit=unit,
            notes=notes,
            carriers=carrier_styles(records, slices),
            data=ChartData(
                columns=["bus", "carrier", "value"],
                rows=[
                    [pie.name, carrier, value]
                    for pie in pies
                    for carrier, value in pie.capacity.items()
                ],
            ),
        )


SOURCE = CapacityMapSource()
