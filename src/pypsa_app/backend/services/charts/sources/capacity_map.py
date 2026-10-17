"""The `capacity_map` source: capacity by carrier as a pie at every bus.

Buses without coordinates are not drawn (noted). Only generators and storage units
are queried: line and link ratings are transmission or conversion, and a store's
capacity is energy, not power.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Final, Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.services.charts.aggregate import pair_frame
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.geo import BASEMAP, BusPie, geo_pies
from pypsa_app.backend.services.charts.spec import (
    ChartData,
    ChartRenderError,
    ChartSpec,
)
from recordstats.errors import ComponentNotFoundError
from recordstats.views import record_sql

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from recordstats.vocabulary import Metric


_SITED = ("Generator", "StorageUnit")
"""The components whose capacity is MW at a bus; a Store is MWh, so not drawn."""


class CapacityMapQuery(BaseModel):
    """Which capacity to draw, and for which carriers."""

    model_config = ConfigDict(extra="forbid")

    metric: Literal["optimal_capacity", "installed_capacity"] = Field(
        default="optimal_capacity",
        description="optimal_capacity needs a solved network.",
    )
    carrier: list[str] | None = Field(
        default=None, description="Keep only these carriers; unset keeps all."
    )


def _coordinates(record: Path) -> dict[str, tuple[float, float]]:
    """`bus -> (x, y)` for the buses the record places on the map."""
    with record_sql(record) as sql:
        try:
            view = sql.static("Bus")
        except ComponentNotFoundError:
            return {}
        columns = sql.static_columns("Bus")
        if "x" not in columns or "y" not in columns:
            return {}
        rows = sql.query(f"SELECT name, x, y FROM {view}")  # noqa: S608 our own view name
    located: dict[str, tuple[float, float]] = {}
    for name, x, y in rows.itertuples(index=False):
        if not (math.isfinite(x) and math.isfinite(y)) or (x == 0 and y == 0):
            continue
        located[str(name)] = (float(x), float(y))
    return located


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
        "Capacity of one network as a pie per bus on a map of Europe, sliced "
        "by carrier. metric picks optimal or installed capacity, carrier "
        "keeps some carriers. Buses without coordinates, or at exactly (0, 0), "
        "are not drawn."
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
        """Compute the capacity by (bus, carrier), place the buses, compile."""
        params = cast("CapacityMapQuery", query)  # parse_definition validated it
        frame, unit = pair_frame(
            params.metric,
            ("bus", "carrier"),
            records,
            network_ids,
            components=_SITED,
            allow_empty=True,
        )
        stores = _stores_left_out(records, network_ids, params.metric)
        sited = not frame.empty
        frame = frame[frame["value"] > 0]
        if not sited:
            msg = (
                "the capacity map draws only generators and storage units, and "
                "this network has none; links are conversion or transmission, "
                "so they are not drawn"
            )
            if stores:
                msg += (
                    f"; its {stores} store(s) are left out too, since store "
                    "capacity is energy (MWh) and the pies are power (MW)"
                )
            raise ChartRenderError(msg)
        if frame.empty and params.metric == "optimal_capacity":
            msg = (
                "no optimal capacity to draw: the network looks unsolved, so "
                "use metric installed_capacity instead"
            )
            raise ChartRenderError(msg)
        if params.carrier is not None:
            frame = frame[frame["carrier"].isin(params.carrier)]
        if frame.empty:
            hint = (
                "check the carrier names"
                if params.metric == "installed_capacity"
                else "check the carrier names, or use metric installed_capacity"
            )
            msg = f"no capacity to draw for this metric and carrier selection; {hint}"
            raise ChartRenderError(msg)
        located = _coordinates(records[0])
        per_bus: dict[str, dict[str, float]] = {}
        for bus, carrier, value in zip(
            frame["bus"], frame["carrier"], frame["value"], strict=True
        ):
            per_bus.setdefault(str(bus), {})[str(carrier)] = float(value)
        dropped = [bus for bus in per_bus if bus not in located]
        pies = [
            BusPie(bus, *located[bus], capacity)
            for bus, capacity in per_bus.items()
            if bus in located
        ]
        if not pies:
            msg = (
                "no bus carrying capacity has coordinates (buses at exactly "
                "(0, 0) count as unplaced), so there is no map to draw"
            )
            raise ChartRenderError(msg)
        drawn, basemap = geo_pies(pies, unit)
        notes = (
            [
                (
                    f"{len(dropped)} bus(es) without coordinates (or at exactly "
                    "(0, 0)) are not on the map"
                )
            ]
            if dropped
            else []
        )
        if stores:
            notes.append(
                f"{stores} store(s) left out: store capacity is energy (MWh), "
                "the pies are power (MW)"
            )
        names = {c for pie in pies for c in pie.capacity}
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            maps={BASEMAP: basemap},
            unit=unit,
            notes=notes,
            carriers=carrier_styles(records, names),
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
