"""Treemaps: an outer group, its members inside, sized by value."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.services.charts.compilers.axes import Drawn, clamp_height
from pypsa_app.backend.services.charts.compilers.frames import (
    color_key,
    label,
    number,
)
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    import pandas as pd

_BASE_HEIGHT = 340
_PER_LEAF = 3
_TITLE_PX = 28
_GAP_PX = 16
# Kept clear below the last panel so its bottom cells are not cut by the canvas.
_EDGE_PX = 12
REVENUES = "revenues"
COSTS = "costs"
# What a panel is called on the canvas; the ids above stay the panel keys.
_PANEL_TITLES = {COSTS: "System cost", REVENUES: "Revenues"}
# Inset of a panel title from the canvas edge, matching the cartesian grid.
_TITLE_INSET = 8


def _panel(
    frame: pd.DataFrame, outer: str, inner: str, *, name: str, top: int, height: int
) -> dict[str, Any]:
    """One treemap series: `outer` groups with `inner` leaves of `|value|`.

    `frame` holds finite, non-zero values only (`treemap` filtered them).
    """
    groups: list[dict[str, Any]] = []
    for key, part in frame.groupby(outer, sort=False):
        children = [
            {
                "name": label(member),
                "value": abs(float(v)),
                "colorKey": color_key(inner, label(member)),
            }
            for member, v in zip(part[inner], part["value"], strict=True)
        ]
        groups.append(
            {
                "name": label(key),
                "colorKey": color_key(outer, label(key)),
                "children": children,
            }
        )
    return {
        "type": "treemap",
        "name": name,
        "data": groups,
        "top": top,
        "height": height,
        "left": 0,
        "right": 0,
        "roam": False,
        "nodeClick": False,
        "breadcrumb": {"show": False},
        "label": {"show": True, "formatter": "{b}"},
        "upperLabel": {"show": True, "height": 20},
        "levels": [
            {"itemStyle": {"gapWidth": 3, "borderWidth": 0}},
            {"itemStyle": {"gapWidth": 1, "borderWidth": 0}},
        ],
    }


def treemap(frame: pd.DataFrame, outer: str, inner: str, unit: str | None) -> Drawn:
    """`value` by (`outer`, `inner`) as a two-level treemap.

    A negative value is a revenue: a treemap has no room for it beside the
    costs, so revenues get a panel of their own below, drawn by magnitude.
    Zero and missing values are dropped. Every group and leaf carries
    `colorKey` and its raw id as `name`.
    """
    finite = frame[frame["value"].map(lambda v: number(v) not in (None, 0.0))]
    costs = finite[finite["value"] > 0]
    revenues = finite[finite["value"] < 0]
    if finite.empty:
        msg = "every value is zero; nothing to draw"
        raise ChartRenderError(msg)
    suffix = f" {unit}" if unit else ""
    panels = [
        (title, part, _BASE_HEIGHT + _PER_LEAF * len(part) if title == COSTS else 200)
        for title, part in ((COSTS, costs), (REVENUES, revenues))
        if not part.empty
    ]
    if len(panels) == 1:
        title, part, wanted = panels[0]
        height = clamp_height(wanted)
        option: dict[str, Any] = {
            "tooltip": {"trigger": "item", "formatter": "{b}: {c}" + suffix},
            "series": [
                _panel(
                    part,
                    outer,
                    inner,
                    name=_PANEL_TITLES[title],
                    top=0,
                    height=height - _EDGE_PX,
                )
            ],
        }
        return Drawn(option, height)
    wanted_total = (
        sum(w for _, _, w in panels) + len(panels) * _TITLE_PX + _GAP_PX + _EDGE_PX
    )
    height = clamp_height(wanted_total)
    scale = (height - _EDGE_PX - _GAP_PX - len(panels) * _TITLE_PX) / sum(
        w for _, _, w in panels
    )
    titles: list[dict[str, Any]] = []
    series: list[dict[str, Any]] = []
    top = 0
    for index, (title, part, wanted) in enumerate(panels):
        titles.append(
            {
                "id": f"panel-{index}",
                "text": _PANEL_TITLES[title],
                "left": _TITLE_INSET,
                "top": top + _TITLE_INSET // 2,
            }
        )
        top += _TITLE_PX
        panel_height = round(wanted * scale)
        series.append(
            _panel(
                part,
                outer,
                inner,
                name=_PANEL_TITLES[title],
                top=top,
                height=panel_height,
            )
        )
        top += panel_height + _GAP_PX
    option = {
        "title": titles,
        "tooltip": {"trigger": "item", "formatter": "{a} · {b}: {c}" + suffix},
        "series": series,
    }
    return Drawn(option, height)


__all__ = ["COSTS", "REVENUES", "treemap"]
