"""Pies on a map: one pie of capacity by carrier at every located bus."""

from __future__ import annotations

import importlib.resources
import json
import math
from dataclasses import dataclass, field
from functools import cache
from typing import Any, cast

from pypsa_app.backend.services.charts.compilers.axes import (
    LEGEND,
    Drawn,
    clamp_height,
)
from pypsa_app.backend.services.charts.compilers.frames import color_key, number
from pypsa_app.backend.services.charts.spec import ChartRenderError

BASEMAP = "europe_countries"
"""The key the outline travels under in `ChartSpec.maps`, and `geo.map` names."""
_BASEMAP_FILE = "basemaps/europe_countries.json"
_HEIGHT = 480
_MIN_RADIUS = 6
_RADIUS_RANGE = 22
_MIN_PAD_LON = 1.5
_MIN_PAD_LAT = 1.0
_PAD_SHARE = 0.15


@dataclass(frozen=True)
class BusPie:
    """A bus, where it sits, and its capacity by carrier."""

    name: str
    lon: float
    lat: float
    capacity: dict[str, float] = field(default_factory=dict)


@cache
def _basemap_text() -> str:
    package = "pypsa_app.backend.services.charts"
    return importlib.resources.files(package).joinpath(_BASEMAP_FILE).read_text()


def basemap() -> dict[str, Any]:
    """The bundled Europe country outlines (Natural Earth 110m, clipped)."""
    return cast("dict[str, Any]", json.loads(_basemap_text()))


def _bounds(points: list[BusPie]) -> list[list[float]]:
    """`boundingCoords` framing the buses with a margin, not the whole outline."""
    lons = [p.lon for p in points]
    lats = [p.lat for p in points]
    pad_lon = max(_MIN_PAD_LON, (max(lons) - min(lons)) * _PAD_SHARE)
    pad_lat = max(_MIN_PAD_LAT, (max(lats) - min(lats)) * _PAD_SHARE)
    return [
        [round(min(lons) - pad_lon, 2), round(max(lats) + pad_lat, 2)],
        [round(max(lons) + pad_lon, 2), round(min(lats) - pad_lat, 2)],
    ]


def geo_pies(buses: list[BusPie], unit: str | None) -> tuple[Drawn, dict[str, Any]]:
    """A pie per bus over the basemap, and the basemap to carry in `maps`.

    A pie's radius grows with the square root of its bus total. Slices of zero
    or missing capacity are left out, and so are buses left with none. Every
    slice carries `colorKey` (carrier dimension) and the raw carrier as `name`.
    """
    series: list[dict[str, Any]] = []
    carriers: list[str] = []
    drawn_buses: list[BusPie] = []
    totals = {
        b.name: sum(v for c in b.capacity.values() if (v := number(c)) and v > 0)
        for b in buses
    }
    largest = max(totals.values(), default=0.0)
    if largest <= 0:
        msg = "every bus has zero capacity; nothing to draw"
        raise ChartRenderError(msg)
    for bus in buses:
        slices = [
            (carrier, v)
            for carrier, value in bus.capacity.items()
            if (v := number(value)) and v > 0
        ]
        if not slices:
            continue
        drawn_buses.append(bus)
        carriers.extend(c for c, _ in slices if c not in carriers)
        radius = _MIN_RADIUS + _RADIUS_RANGE * math.sqrt(totals[bus.name] / largest)
        series.append(
            {
                "type": "pie",
                "name": bus.name,
                "coordinateSystem": "geo",
                "center": [bus.lon, bus.lat],
                "radius": round(radius, 1),
                "label": {"show": False},
                "labelLine": {"show": False},
                "emphasis": {"scale": False},
                "data": [
                    {"name": c, "value": v, "colorKey": color_key("carrier", c)}
                    for c, v in slices
                ],
            }
        )
    suffix = f" {unit}" if unit else ""
    option: dict[str, Any] = {
        "legend": {**LEGEND, "data": carriers},
        "tooltip": {"trigger": "item", "formatter": "{a} · {b}: {c}" + suffix},
        "geo": {
            "map": BASEMAP,
            "roam": False,
            "boundingCoords": _bounds(drawn_buses),
            "left": 8,
            "right": 8,
            "top": 8,
            "bottom": 8,
            "emphasis": {"disabled": True},
            "select": {"disabled": True},
        },
        "series": series,
    }
    return Drawn(option, clamp_height(_HEIGHT)), basemap()
