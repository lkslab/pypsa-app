"""The bundled outlines: Europe for a resource map without its context, the
world's countries for a price map's regions."""

from __future__ import annotations

import importlib.resources
import json
from functools import cache
from typing import Any, cast

import shapely

_BASEMAP_FILE = "basemaps/europe_countries.json"


@cache
def _basemap_text() -> str:
    package = "pypsa_app.backend.services.charts"
    return importlib.resources.files(package).joinpath(_BASEMAP_FILE).read_text()


def basemap() -> dict[str, Any]:
    """The bundled Europe country outlines (Natural Earth 110m, clipped)."""
    return cast("dict[str, Any]", json.loads(_basemap_text()))


_WORLD_FILE = "basemaps/world_countries.json"


@cache
def world_countries() -> tuple[tuple[str | None, str, Any], ...]:
    """The world's countries (Natural Earth 110m): ISO code (None for a few
    disputed areas), name and shapely geometry each."""
    package = "pypsa_app.backend.services.charts"
    data = json.loads(
        importlib.resources.files(package).joinpath(_WORLD_FILE).read_text()
    )
    return tuple(
        (
            f["properties"]["iso"],
            f["properties"]["name"],
            shapely.geometry.shape(f["geometry"]),
        )
        for f in data["features"]
    )
