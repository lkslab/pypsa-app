"""The `capacity_map` recipe: capacity by carrier as a pie at every bus.

The numbers are the engine's `optimal_capacity` or `installed_capacity`
grouped by `[bus, carrier]`; a bus sits where the record's static `Bus` `x`
and `y` put it. A bus without coordinates (empty, or the `0, 0` pypsa leaves
on a bus nobody placed) is not drawn, and a note names how many. Only
generation and storage components are queried: a line or link rating is
transmission capacity, not something to slice a bus pie with.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.kernel.record import ComponentNotFoundError
from pypsa_app.backend.kernel.record_views import record_sql
from pypsa_app.backend.services.charts.aggregate import pair_frame
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.geo import BASEMAP, BusPie, geo_pies
from pypsa_app.backend.services.charts.spec import ChartRenderError, ChartSpec

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


_SITED = ("Generator", "StorageUnit", "Store")
"""The components whose capacity is generation or storage at a bus."""


class CapacityMapParams(BaseModel):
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


class CapacityMapRecipe:
    """Capacity of one network as pies on a map."""

    name = "capacity_map"
    description = (
        "Capacity of one network as a pie per bus on a map of Europe, sliced "
        "by carrier. metric picks optimal or installed capacity, carrier "
        "keeps some carriers. Buses without coordinates, or at exactly (0, 0), "
        "are not drawn."
    )
    params_model = CapacityMapParams
    max_networks = 1
    lint = False

    def render(
        self,
        params: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],
    ) -> ChartSpec:
        """Compute the capacity by (bus, carrier), place the buses, compile."""
        params = cast("CapacityMapParams", params)  # render_recipe validated it
        frame, unit = pair_frame(
            params.metric,
            ("bus", "carrier"),
            records,
            network_ids,
            components=_SITED,
            allow_empty=True,
        )
        frame = frame[frame["value"] > 0]
        if frame.empty and params.metric == "optimal_capacity":
            msg = (
                "no optimal capacity to draw: the network looks unsolved, so "
                "use metric installed_capacity instead"
            )
            raise ChartRenderError(msg)
        if params.carrier is not None:
            frame = frame[frame["carrier"].isin(params.carrier)]
        if frame.empty:
            msg = (
                "no capacity to draw for this metric and carrier selection; "
                "check the carrier names, or use metric installed_capacity"
            )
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
        names = {c for pie in pies for c in pie.capacity}
        return ChartSpec(
            recipe=self.name,
            option=drawn.option,
            height=drawn.height,
            maps={BASEMAP: basemap},
            unit=unit,
            notes=notes,
            carriers=carrier_styles(records, names),
        )


RECIPE = CapacityMapRecipe()
