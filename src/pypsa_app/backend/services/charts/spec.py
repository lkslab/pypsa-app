"""The rendered chart: a theme-neutral option plus what styles it."""

from __future__ import annotations

import math
import numbers
from typing import Any

import pandas as pd
from pydantic import BaseModel, Field

from pypsa_app.backend.errors import DomainError

# The render cache key carries this. Bump it whenever any compiler or source
# changes its output, so cached renders from the old engine are never served.
ENGINE_SALT = "4"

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
    # The facet column. Compilers read it; it never leaves the server, so the
    # public encoding and its schema stay as they were.
    facet: str | None = Field(default=None, exclude=True)


class ChartData(BaseModel):
    """The tidy frame a source drew: column names and row-major cells."""

    columns: list[str]
    rows: list[list[str | float | None]]

    @classmethod
    def from_frame(cls, frame: pd.DataFrame) -> ChartData:
        """`frame` as strings, floats and nulls, so it serialises as JSON."""
        rows = [
            [_cell(v) for v in raw] for raw in frame.itertuples(index=False, name=None)
        ]
        return cls(columns=[str(c) for c in frame.columns], rows=rows)


def _cell(value: object) -> str | float | None:
    if pd.isna(value):
        return None
    if isinstance(value, numbers.Real) and not isinstance(value, bool):
        return float(value) if math.isfinite(value) else None
    return str(value)


class ChartSpec(BaseModel):
    """One rendered chart whose `option` is theme-neutral: series and data items
    carry `colorKey` and a raw `name` for the client to resolve.
    """

    source: str
    form: str
    option: dict[str, Any]
    height: int = DEFAULT_HEIGHT
    maps: dict[str, Any] = Field(default_factory=dict)
    unit: str | None = None
    notes: list[str] = Field(default_factory=list)
    carriers: dict[str, CarrierStyle] = Field(default_factory=dict)
    encoding: Encoding | None = None
    data: ChartData | None = None
