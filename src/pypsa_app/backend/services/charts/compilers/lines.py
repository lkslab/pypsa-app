"""Line and area charts over a time or category x."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.services.charts.compilers.axes import (
    LINE_TOOLTIP,
    TOTAL,
    Drawn,
    category_axis,
    grid,
    legend,
    time_axis,
    value_axis,
)
from pypsa_app.backend.services.charts.compilers.frames import (
    align,
    color_key,
    pairs,
    series_groups,
    x_labels,
)
from pypsa_app.backend.services.charts.spec import DEFAULT_HEIGHT

if TYPE_CHECKING:
    import pandas as pd

    from pypsa_app.backend.services.charts.spec import Encoding


def lines(
    frame: pd.DataFrame,
    enc: Encoding,
    unit: str | None,
    *,
    area: bool,
    categories: list[str] | None = None,
) -> Drawn:
    """Lines (or stacked areas) over `enc.x`, one series per `enc.series` value.

    Stacked kinds use `stackStrategy: "samesign"`, so withdrawal stacks
    below zero instead of cancelling supply. Given `categories` set a category
    x (panels of one facet share them).
    """
    groups = series_groups(frame, enc)
    if enc.time:
        categories = []
    elif categories is None:
        categories = x_labels(frame, enc)
    series: list[dict[str, Any]] = []
    for name, part in groups:
        item: dict[str, Any] = {
            "type": "line",
            "name": name,
            "showSymbol": False,
            "emphasis": {"focus": "series"},
            "colorKey": color_key(enc.series or TOTAL, name),
            "data": pairs(part, enc) if enc.time else align(part, enc, categories),
        }
        if area:
            item["stack"] = "total"
            item["stackStrategy"] = "samesign"
            item["areaStyle"] = {}
        series.append(item)
    option: dict[str, Any] = {
        "grid": grid(horizontal=False),
        "xAxis": time_axis()
        if enc.time
        else category_axis(categories, horizontal=False),
        "yAxis": value_axis(unit),
        "tooltip": LINE_TOOLTIP,
        "series": series,
    }
    if enc.series is not None:
        option["legend"] = legend([name for name, _ in groups])
    return Drawn(option, DEFAULT_HEIGHT)
