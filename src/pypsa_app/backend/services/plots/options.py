"""ECharts option builders shared across plot kinds.

Never emits a `title` key - the client owns the chart's heading (from
`FrameDefaults`/the render response), matching the assistant's own figure
contract (`services.figures.spec`).
"""

from __future__ import annotations

from typing import Any, Literal


def categorical_bar(
    labels: list[str], values: list[float], *, horizontal: bool, unit: str | None
) -> dict[str, Any]:
    """One bar series over a category axis, `labels`/`values` in lockstep order.

    `horizontal` swaps which axis carries the categories; the value axis
    carries `unit` as its axis name when given.
    """
    category_axis: dict[str, Any] = {"type": "category", "data": labels}
    value_axis: dict[str, Any] = {"type": "value"}
    if unit:
        value_axis["name"] = unit
    series = [{"type": "bar", "data": values}]

    option: dict[str, Any] = {"tooltip": {"trigger": "axis"}, "series": series}
    if horizontal:
        option["xAxis"] = value_axis
        option["yAxis"] = category_axis
    else:
        option["xAxis"] = category_axis
        option["yAxis"] = value_axis
    return option


def time_series(
    steps: list[str],
    series: list[tuple[str, list[float | None]]],
    *,
    kind: Literal["line", "area"],
    unit: str | None,
    datetime_axis: bool,
) -> dict[str, Any]:
    """One ECharts series per `series` group over a shared step axis.

    Every group's values are already aligned with `steps` (same length,
    lockstep order) by the caller. `kind="area"` stacks every series with
    `stackStrategy: "samesign"` (so a negative and a positive series each
    build their own stack rather than cancelling into one), `kind="line"`
    leaves them unstacked.

    `datetime_axis` picks the x-axis type, and with it how each datum is
    encoded. A category axis carries `steps` (snapshot positions) as its
    `data` and every series is a bare list of values, matched to it by index.
    A time axis ignores `xAxis.data` entirely, and ECharts reads a bare
    scalar datum on one as both its x and its y (`value[dimIndex]` only
    applies to an array datum), which plotted every step at `x = y`
    milliseconds after the epoch: a sorted straight line under a row of
    overlapping `00:00:00` labels. So on a time axis each datum is the
    `[iso_step, value]` pair itself and the axis carries no `data`.
    """
    x_axis: dict[str, Any] = {"type": "time" if datetime_axis else "category"}
    if not datetime_axis:
        x_axis["data"] = steps
    y_axis: dict[str, Any] = {"type": "value"}
    if unit:
        y_axis["name"] = unit

    echarts_series: list[dict[str, Any]] = []
    for name, values in series:
        data: list[Any] = (
            [[step, value] for step, value in zip(steps, values, strict=True)]
            if datetime_axis
            else list(values)
        )
        one: dict[str, Any] = {"name": name, "type": "line", "data": data}
        if kind == "area":
            one["areaStyle"] = {}
            one["stack"] = "total"
            one["stackStrategy"] = "samesign"
        echarts_series.append(one)

    return {
        "tooltip": {"trigger": "axis"},
        "legend": {"data": [name for name, _ in series]},
        "dataZoom": [{"type": "inside"}, {"type": "slider"}],
        "xAxis": x_axis,
        "yAxis": y_axis,
        "series": echarts_series,
    }


def heatmap(
    steps: list[str],
    members: list[str],
    values: list[list[float | None]],
    *,
    unit: str | None,
) -> dict[str, Any]:
    """One heatmap series over a step x member grid, `values[step_index][member_index]`.

    `visualMap`'s `min`/`max` come from the data itself - no explicit colors,
    the client themes the gradient. A `None` cell (a member with no value at
    that step) is omitted from the series data, matching an ECharts heatmap's
    own sparse-data convention.
    """
    data = [
        [step_index, member_index, value]
        for step_index, row in enumerate(values)
        for member_index, value in enumerate(row)
        if value is not None
    ]
    present = [value for _, _, value in data]
    visual_map: dict[str, Any] = {
        "min": min(present) if present else 0.0,
        "max": max(present) if present else 0.0,
        "calculable": True,
        "orient": "horizontal",
    }
    if unit:
        visual_map["text"] = [unit, ""]

    return {
        "tooltip": {"trigger": "item"},
        "xAxis": {"type": "category", "data": steps},
        "yAxis": {"type": "category", "data": members},
        "visualMap": visual_map,
        "series": [{"type": "heatmap", "data": data}],
    }
