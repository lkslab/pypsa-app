"""ECharts option builders shared across plot kinds.

Never emits a `title` key - the client owns the chart's heading (from
`FrameDefaults`/the render response), matching the assistant's own figure
contract (`services.agent.figure_spec`).
"""

from __future__ import annotations

from typing import Any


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
