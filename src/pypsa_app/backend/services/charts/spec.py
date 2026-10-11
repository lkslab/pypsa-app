"""The rendered chart: a theme-neutral option plus what styles it."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from pypsa_app.backend.errors import DomainError

# The render cache key carries this. Bump it whenever any compiler or recipe
# changes its output, so cached renders from the old engine are never served.
ENGINE_SALT = "1"

# A chart is drawn between these heights, in pixels.
MIN_HEIGHT = 240
MAX_HEIGHT = 960
DEFAULT_HEIGHT = 360


class ChartRenderError(DomainError):
    """A chart cannot be drawn from what was asked for."""

    status_code = 422


class ColorKey(BaseModel):
    """A dimension and a raw id: what the client resolves colour and name from."""

    dimension: str
    value: str


class CarrierStyle(BaseModel):
    """A record carrier's own `color` and `nice_name`, theme-free."""

    color: str | None = None
    nice_name: str | None = None


class Encoding(BaseModel):
    """Which frame column sits on x, which splits series, and whether x is time."""

    x: str | None = None
    series: str | None = None
    time: bool = False


class ChartSpec(BaseModel):
    """One rendered chart.

    `option` is theme-neutral: no colours. Every series, and every
    pie/sankey/treemap/graph data item, carries `colorKey` and its raw id as
    `name`; the client resolves colour and display name from them. Heatmap
    series are exempt: they colour through the `visualMap`'s `colorKey`, and
    the client resolves the y-axis member display names from `encoding.series`
    plus `carriers`.
    """

    recipe: str
    option: dict[str, Any]
    height: int = DEFAULT_HEIGHT
    maps: dict[str, Any] = Field(default_factory=dict)
    unit: str | None = None
    notes: list[str] = Field(default_factory=list)
    carriers: dict[str, CarrierStyle] = Field(default_factory=dict)
    encoding: Encoding | None = None
