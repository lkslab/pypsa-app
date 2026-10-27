"""Bar charts: one bar per x category, one series per series value."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.schemas.charts import DEFAULT_HEIGHT
from pypsa_app.backend.services.charts.compilers.axes import (
    BAR_MAX_WIDTH,
    BAR_TOOLTIP,
    STACK_TOOLTIP,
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

if TYPE_CHECKING:
    import pandas as pd

    from pypsa_app.backend.schemas.charts import Encoding


# A vertical chart grows from this height by this much per category up to the default.
VERTICAL_BASE = 200
VERTICAL_PER_BAR = 40


def bar_layout(frame: pd.DataFrame, enc: Encoding) -> tuple[list[str], bool]:
    """The category order and horizontal choice `bars` draws `frame` with.

    Many or long categories flip the chart horizontal, biggest on top. With
    `enc.facet` set the totals add up over the panels, so they share one order.
    """
    categories = x_labels(frame, enc)
    horizontal = not enc.time and goes_horizontal(categories)
    if not horizontal:
        return categories, horizontal
    parts = (
        [frame]
        if enc.facet is None
        else [part for _, part in frame.groupby(enc.facet, sort=False)]
    )
    totals = [0.0] * len(categories)
    for part in parts:
        values = [align(p, enc, categories) for _, p in series_groups(part, enc)]
        for i in range(len(categories)):
            totals[i] += abs(sum(v[i] or 0.0 for v in values))
    order = sorted(range(len(categories)), key=lambda i: -totals[i])
    return [categories[i] for i in order], horizontal


def bars(
    frame: pd.DataFrame,
    enc: Encoding,
    unit: str | None,
    *,
    stacked: bool,
    categories: list[str] | None = None,
) -> Drawn:
    """Bars over `enc.x`, one series per `enc.series` value.

    The categories come from `bar_layout` unless given, in which case they keep
    their order (panels of one facet share them). A chart without a series
    dimension is one series whose bars each carry their category's `colorKey`.
    """
    if categories is None:
        categories, horizontal = bar_layout(frame, enc)
    else:
        horizontal = not enc.time and goes_horizontal(categories)
    groups = series_groups(frame, enc)
    values = {name: align(part, enc, categories) for name, part in groups}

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
        "tooltip": STACK_TOOLTIP if stacked and enc.series is not None else BAR_TOOLTIP,
        "series": series,
    }
    if enc.series is not None:
        option["legend"] = legend(list(values))
    return Drawn(option, _height(len(categories), len(values), stacked, horizontal))


def _height(n_categories: int, n_series: int, stacked: bool, horizontal: bool) -> int:  # noqa: FBT001
    if not horizontal:
        # a handful of bars needs less sky over it than a full row
        return clamp_height(
            min(DEFAULT_HEIGHT, VERTICAL_BASE + VERTICAL_PER_BAR * n_categories)
        )
    per_category = 1 if stacked else n_series
    return clamp_height(80 + n_categories * (10 + 9 * per_category))
