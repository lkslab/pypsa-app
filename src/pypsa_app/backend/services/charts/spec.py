"""The rendered chart's engine constants, error and frame conversion."""

from __future__ import annotations

import math
import numbers

import pandas as pd

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.schemas.charts import ChartData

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


def chart_data(frame: pd.DataFrame) -> ChartData:
    """`frame` as strings, floats and nulls, so it serialises as JSON."""
    rows = [[_cell(v) for v in raw] for raw in frame.itertuples(index=False, name=None)]
    return ChartData(columns=[str(c) for c in frame.columns], rows=rows)


def _cell(value: object) -> str | float | None:
    if pd.isna(value):
        return None
    if isinstance(value, numbers.Real) and not isinstance(value, bool):
        return float(value) if math.isfinite(value) else None
    return str(value)
