"""The bus placement rule shared by the map and the capacity chart."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import pandas as pd

if TYPE_CHECKING:
    from recordstats.reader import RecordReader

# Matches `explore()`, outside it a coordinate is a placeholder, not a place.
LON_RANGE = (-180.0, 180.0)
LAT_RANGE = (-90.0, 90.0)

_COLUMNS = ["name", "carrier", "location", "x", "y"]


def _placeable(x: Any, y: Any) -> bool:
    """Both coordinates present, finite, and within the lon/lat range."""
    if x is None or y is None:
        return False
    try:
        xf, yf = float(x), float(y)
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(xf) and math.isfinite(yf)):
        return False
    return LON_RANGE[0] <= xf <= LON_RANGE[1] and LAT_RANGE[0] <= yf <= LAT_RANGE[1]


def bus_locations(reader: RecordReader) -> pd.DataFrame:
    """One row per bus, ordered by name, with its folded location and coordinates.

    A bus' `location` is its `location` value when that is a non-empty string,
    else its own name. Its `x`/`y` are the location-named bus' own coordinates
    when that bus exists and they are valid, else the bus' own when valid, else
    `NaN`.
    """
    if "Bus" not in reader.components:
        return pd.DataFrame({c: [] for c in _COLUMNS})
    buses = reader.static("Bus").sort_values("name").reset_index(drop=True)
    names = buses["name"].tolist()
    own = buses["name"] if "location" not in buses.columns else buses["location"]
    locations = [
        v if isinstance(v, str) and v != "" else name
        for v, name in zip(own, names, strict=True)
    ]
    carrier = buses["carrier"] if "carrier" in buses.columns else [None] * len(buses)
    if "x" not in buses.columns or "y" not in buses.columns:
        return pd.DataFrame(
            {
                "name": names,
                "carrier": carrier,
                "location": locations,
                "x": math.nan,
                "y": math.nan,
            }
        )

    pairs = list(zip(buses["x"], buses["y"], strict=True))
    valid = {
        name: (float(x), float(y))
        for name, (x, y) in zip(names, pairs, strict=True)
        if _placeable(x, y)
    }
    placed = [
        valid.get(location, (float(x), float(y)) if _placeable(x, y) else None)
        for location, (x, y) in zip(locations, pairs, strict=True)
    ]
    return pd.DataFrame(
        {
            "name": names,
            "carrier": carrier,
            "location": locations,
            "x": [p[0] if p else math.nan for p in placed],
            "y": [p[1] if p else math.nan for p in placed],
        }
    )
