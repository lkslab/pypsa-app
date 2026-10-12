"""Frame to series plumbing shared by the compilers."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import pandas as pd

from pypsa_app.backend.services.charts.compilers.axes import TOTAL
from pypsa_app.backend.services.charts.spec import ColorKey

if TYPE_CHECKING:
    from pypsa_app.backend.services.charts.spec import Encoding


def label(value: object) -> str:
    """A category or series label: ISO for timestamps, the raw id otherwise."""
    if isinstance(value, pd.Timestamp):
        return str(value.isoformat())
    return str(value)


def number(value: object) -> float | None:
    """A JSON-safe number: missing and non-finite values are `None`."""
    if value is None or not isinstance(value, (int, float)) or math.isnan(value):
        return None
    return float(value) if math.isfinite(value) else None


def color_key(dimension: str, value: str) -> dict[str, str]:
    """A `colorKey` payload."""
    return ColorKey(dimension=dimension, value=value).model_dump()


def series_groups(frame: pd.DataFrame, enc: Encoding) -> list[tuple[str, pd.DataFrame]]:
    """The frame split into one piece per series, in first-seen order.

    Without a series dimension the whole frame is one `total` piece.
    """
    if enc.series is None:
        return [(TOTAL, frame)]
    return [(label(key), part) for key, part in frame.groupby(enc.series, sort=False)]


def x_labels(frame: pd.DataFrame, enc: Encoding) -> list[str]:
    """The distinct x values in first-seen order; one `total` without an x column."""
    if enc.x is None:
        return [TOTAL]
    return [label(v) for v in frame[enc.x].drop_duplicates()]


def x_dimension(enc: Encoding) -> str:
    """The colorKey dimension of what x carries."""
    return enc.x or TOTAL


def align(
    part: pd.DataFrame, enc: Encoding, categories: list[str]
) -> list[float | None]:
    """`part`'s values on `categories`, `None` where it has none."""
    if enc.x is None:
        return [number(part["value"].iloc[0])] if len(part) else [None]
    by_x = {
        label(x): number(v) for x, v in zip(part[enc.x], part["value"], strict=True)
    }
    return [by_x.get(c) for c in categories]


def pairs(part: pd.DataFrame, enc: Encoding) -> list[list[Any]]:
    """`part` as `[x, value]` pairs in frame order."""
    assert enc.x is not None  # noqa: S101
    return [
        [label(x), number(v)] for x, v in zip(part[enc.x], part["value"], strict=True)
    ]
