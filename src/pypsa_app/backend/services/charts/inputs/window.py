"""The window of a file-bound figure: its frame, mask and context shapes."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import shapely

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.chart_inputs import FileWindow
from pypsa_app.backend.services.charts.inputs.readers import local_path, read_vector

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from pypsa_app.backend.schemas.chart_inputs import Bbox, Window

__all__ = ["CONTEXT_TOLERANCE", "Frame", "resolve_window"]

CONTEXT_TOLERANCE = 0.01  # degrees


@dataclass(frozen=True)
class Frame:
    """Where a figure looks: its bbox, the shape cells outside which are null, and
    the context features drawn behind the data.
    """

    bbox: Bbox
    mask: shapely.Geometry | None = None
    context: list[dict[str, Any]] | None = None


def resolve_window(
    window: Window | None, locals_: Mapping[str, Path], default_bbox: Bbox
) -> Frame:
    """The frame of `window`: a bbox as given, a file's selected shapes, else the
    data's own `default_bbox`.
    """
    if window is None:
        return Frame(default_bbox)
    if not isinstance(window, FileWindow):
        west, south, east, north = window
        if west >= east or south >= north:
            msg = "window must be [west, south, east, north] west<east, south<north"
            raise UnprocessableError(msg)
        return Frame((west, south, east, north))
    features = read_vector(local_path(locals_, window.file))
    if window.property is not None and window.values is not None:
        if window.property not in features.columns:
            msg = (
                f"window property {window.property!r} is not in {window.file}. "
                f"Properties: {', '.join(map(str, features.columns[:-1]))}"
            )
            raise UnprocessableError(msg)
        wanted = {str(v) for v in window.values}
        features = features[features[window.property].astype(str).isin(wanted)]
    if features.empty:
        msg = f"window selects no features of {window.file}"
        raise UnprocessableError(msg)
    mask = shapely.union_all(features.geometry.to_numpy())
    west, south, east, north = (float(v) for v in mask.bounds)
    simple = features.set_geometry(features.geometry.simplify(CONTEXT_TOLERANCE))
    context = json.loads(simple.to_json(drop_id=True))["features"]
    return Frame((west, south, east, north), mask, context)
