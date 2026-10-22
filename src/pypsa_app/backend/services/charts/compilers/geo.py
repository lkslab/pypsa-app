"""The bundled Europe outline a resource map stands on without its context."""

from __future__ import annotations

import importlib.resources
import json
from functools import cache
from typing import Any, cast

_BASEMAP_FILE = "basemaps/europe_countries.json"


@cache
def _basemap_text() -> str:
    package = "pypsa_app.backend.services.charts"
    return importlib.resources.files(package).joinpath(_BASEMAP_FILE).read_text()


def basemap() -> dict[str, Any]:
    """The bundled Europe country outlines (Natural Earth 110m, clipped)."""
    return cast("dict[str, Any]", json.loads(_basemap_text()))
