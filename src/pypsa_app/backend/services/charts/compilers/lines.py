"""Line and area charts over a time or category x."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd

from pypsa_app.backend.schemas.charts import DEFAULT_HEIGHT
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
    label,
    number,
    series_groups,
    x_labels,
)

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.charts import Encoding


def lines(
    frame: pd.DataFrame,
    enc: Encoding,
    unit: str | None,
    *,
    area: bool,
    categories: list[str] | None = None,
) -> Drawn:
    """Lines (or stacked areas) over `enc.x`, one series per `enc.series` value.

    A stacked kind keeps two stacks, supply above zero and withdrawal below
    (`STACKS`), so withdrawal never cancels supply; a series that changes
    sign over x (a battery, run-of-river in a balance) is drawn as two series
    of one name, its positive part in one stack and its negative part in the
    other. ECharts' `samesign` strategy would put a zero point on whichever
    band happens to sit below, so each stack is plain (`all`): a zero stays on
    its own side. Given `categories` set a
    category x (panels of one facet share them).

    Every series runs over the same x, in the same order: ECharts stacks a
    time axis by array index, not by x, and the engine drops a carrier's zero
    rows, so an area fills what a series lacks with 0 (a line leaves a gap).
    """
    groups = series_groups(frame, enc)
    stamps = _stamps(groups, enc) if enc.time else []
    if not enc.time and categories is None:
        categories = x_labels(frame, enc)
    fill = 0.0 if area else None
    scale = max((abs(v) for v in frame["value"] if number(v) is not None), default=0.0)
    series: list[dict[str, Any]] = []
    for name, part in groups:
        values = (
            _on(part, enc, stamps) if enc.time else align(part, enc, categories or [])
        )
        values = [_quiet(v, scale) if v is not None else fill for v in values]
        data: list[Any] = (
            [[x, v] for x, v in zip(stamps, values, strict=True)]
            if enc.time
            else values
        )
        for half in _signs(data) if area else [data]:
            item: dict[str, Any] = {
                "type": "line",
                "name": name,
                "showSymbol": False,
                "emphasis": {"focus": "series"},
                "colorKey": color_key(enc.series or TOTAL, name),
                "data": half,
            }
            if area:
                item["stack"] = STACKS[_negative(half)]
                item["stackStrategy"] = "all"
                item["areaStyle"] = {}
            series.append(item)
    option: dict[str, Any] = {
        "grid": grid(horizontal=False),
        "xAxis": time_axis()
        if enc.time
        else category_axis(categories or [], horizontal=False),
        "yAxis": value_axis(unit),
        "tooltip": LINE_TOOLTIP,
        "series": series,
    }
    if enc.series is not None:
        option["legend"] = legend([name for name, _ in groups])
    return Drawn(option, DEFAULT_HEIGHT)


# A value this small against the largest is float noise, drawn as 0.
_NOISE = 1e-9
# The stack a series joins: supply, or (True) withdrawal.
STACKS = {False: "supply", True: "withdrawal"}


def _negative(data: list[Any]) -> bool:
    return any(v is not None and v < 0 for v in map(_value, data))


def _stamps(groups: list[tuple[str, pd.DataFrame]], enc: Encoding) -> list[str]:
    """Every x any series has, in time order, as labels."""
    assert enc.x is not None  # noqa: S101
    seen = {label(x): x for _, part in groups for x in part[enc.x]}
    return sorted(seen, key=lambda key: pd.Timestamp(seen[key]))


def _on(part: pd.DataFrame, enc: Encoding, stamps: list[str]) -> list[float | None]:
    """`part`'s values on `stamps`, `None` where it has none."""
    assert enc.x is not None  # noqa: S101
    by_x = {
        label(x): number(v) for x, v in zip(part[enc.x], part["value"], strict=True)
    }
    return [by_x.get(stamp) for stamp in stamps]


def _quiet(value: float, scale: float) -> float:
    return 0.0 if abs(value) < _NOISE * scale else value


def _value(point: Any) -> float | None:
    value = point[1] if isinstance(point, list) else point
    return float(value) if isinstance(value, (int, float)) else None


def _signs(data: list[Any]) -> list[list[Any]]:
    """`data` as is when its values keep one sign, else its positive part and
    its negative part, each 0 where the other has the value (a stack takes no
    gap)."""
    values = [_value(p) for p in data]
    if not any(v is not None and v > 0 for v in values) or not any(
        v is not None and v < 0 for v in values
    ):
        return [data]

    def keep(point: Any, *, negative: bool) -> Any:
        v = _value(point)
        kept = v if v is None or (v < 0) == negative else 0.0
        return [point[0], kept] if isinstance(point, list) else kept

    return [
        [keep(p, negative=False) for p in data],
        [keep(p, negative=True) for p in data],
    ]
