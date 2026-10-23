"""The bundled forest mask: forests for a map context whose tiles have none.

OpenFreeMap's tiles carry land cover from zoom 7 only. Below it the context
draws its forests from `basemaps/forest_mask.npz`, a 1/24 degree mask built
from the Copernicus Global Land Service land cover (100 m, 2019, CC-BY-4.0)
by `scripts/build_forest_mask.py`: each row's runs of forest cells become
boxes, merged into one geometry the context simplifies like any area.
"""

from __future__ import annotations

import importlib.resources
import io
import math
from functools import cache
from typing import TYPE_CHECKING, Any

import numpy as np
import shapely

if TYPE_CHECKING:
    from pypsa_app.backend.services.charts.compilers.polygons import Window

__all__ = ["CREDIT", "forest"]

_MASK_FILE = "basemaps/forest_mask.npz"
# CC BY 4.0 asks the source named wherever the mask is drawn.
CREDIT = "forests © Copernicus Global Land Service, CC BY 4.0"


@cache
def _mask() -> tuple[np.ndarray, float, float, float]:
    """The global mask (rows from the north) and its west, north and cell size."""
    package = "pypsa_app.backend.services.charts"
    raw = importlib.resources.files(package).joinpath(_MASK_FILE).read_bytes()
    data = np.load(io.BytesIO(raw))
    rows, cols = (int(v) for v in data["shape"])
    mask = np.unpackbits(data["bits"], axis=1, count=cols).astype(bool)
    west, north, size = (float(v) for v in data["bounds"])
    return mask[:rows], west, north, size


def forest(window: Window) -> Any | None:
    """The forest inside `window` as one shapely geometry, None for none."""
    mask, west, north, size = _mask()
    rows, cols = mask.shape
    c0 = max(0, math.floor((window.west - west) / size))
    c1 = min(cols, math.ceil((window.east - west) / size))
    r0 = max(0, math.floor((north - window.north) / size))
    r1 = min(rows, math.ceil((north - window.south) / size))
    if c0 >= c1 or r0 >= r1:
        return None
    part = mask[r0:r1, c0:c1].astype(np.int8)
    edges = np.diff(np.pad(part, ((0, 0), (1, 1))), axis=1)
    start_row, start_col = np.nonzero(edges == 1)
    _end_row, end_col = np.nonzero(edges == -1)
    if not len(start_row):
        return None
    # in whole cells, so the rows meet exactly and merge; then to degrees
    cells = shapely.union_all(shapely.box(start_col, start_row, end_col, start_row + 1))
    boxes = shapely.transform(
        cells,
        lambda p: np.column_stack(
            (west + (c0 + p[:, 0]) * size, north - (r0 + p[:, 1]) * size)
        ),
    )
    merged = shapely.clip_by_rect(
        boxes, window.west, window.south, window.east, window.north
    )
    return None if merged.is_empty else merged
