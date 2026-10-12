"""Bar charts: one bar per x category, one series per series value."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.services.charts.compilers.axes import (
    BAR_MAX_WIDTH,
    BAR_TOOLTIP,
    TOTAL,
    Drawn,
    category_axis,
    clamp_height,
    goes_horizontal,
    grid,
    legend,
    value_axis,
)
from pypsa_app.backend.services.charts.compilers.frames import (
    align,
    color_key,
    series_groups,
    x_dimension,
    x_labels,
)
from pypsa_app.backend.services.charts.spec import DEFAULT_HEIGHT

if TYPE_CHECKING:
    import pandas as pd

    from pypsa_app.backend.services.charts.spec import Encoding


def bars(
    frame: pd.DataFrame, enc: Encoding, unit: str | None, *, stacked: bool
) -> Drawn:
    """Bars over `enc.x`, one series per `enc.series` value.

    Many or long categories flip the chart horizontal, biggest on top; time
    stays vertical in order. A chart without a series dimension is one series
    whose bars each carry their category's `colorKey`.
    """
    categories = x_labels(frame, enc)
    groups = series_groups(frame, enc)
    values = {name: align(part, enc, categories) for name, part in groups}
    horizontal = not enc.time and goes_horizontal(categories)
    if horizontal:
        totals = [
            abs(sum(v[i] or 0.0 for v in values.values()))
            for i in range(len(categories))
        ]
        order = sorted(range(len(categories)), key=lambda i: -totals[i])
        categories = [categories[i] for i in order]
        values = {name: [v[i] for i in order] for name, v in values.items()}

    dimension = x_dimension(enc)
    series: list[dict[str, Any]] = []
    for name, data in values.items():
        item: dict[str, Any] = {
            "type": "bar",
            "name": name,
            "barMaxWidth": BAR_MAX_WIDTH,
            "emphasis": {"focus": "series"},
        }
        if enc.series is None:
            item["colorKey"] = color_key(TOTAL, TOTAL)
            item["colorBy"] = "data"
            item["data"] = [
                {"name": c, "value": v, "colorKey": color_key(dimension, c)}
                for c, v in zip(categories, data, strict=True)
            ]
        else:
            item["colorKey"] = color_key(enc.series, name)
            item["data"] = data
        if stacked:
            item["stack"] = "total"
            item["stackStrategy"] = "samesign"
        series.append(item)

    cat = category_axis(categories, horizontal=horizontal)
    val = value_axis(unit, horizontal=horizontal)
    option: dict[str, Any] = {
        "grid": grid(horizontal=horizontal),
        "xAxis": val if horizontal else cat,
        "yAxis": cat if horizontal else val,
        "tooltip": BAR_TOOLTIP,
        "series": series,
    }
    if enc.series is not None:
        option["legend"] = legend(list(values))
    return Drawn(option, _height(len(categories), len(values), stacked, horizontal))


def _height(n_categories: int, n_series: int, stacked: bool, horizontal: bool) -> int:  # noqa: FBT001
    if not horizontal:
        return DEFAULT_HEIGHT
    per_category = 1 if stacked else n_series
    return clamp_height(80 + n_categories * (10 + 9 * per_category))
