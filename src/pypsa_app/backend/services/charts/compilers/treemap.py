"""Treemaps: an outer group, its members inside, sized by value."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.services.charts.compilers.axes import Drawn, clamp_height
from pypsa_app.backend.services.charts.compilers.frames import (
    color_key,
    label,
    number,
)
from pypsa_app.backend.services.charts.encoding import FOLDED
from pypsa_app.backend.services.charts.quantity import format_quantity
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from collections.abc import Sequence

    import pandas as pd

# The costs panel's height: a card's width at the golden aspect, give or take.
_COSTS_PX = 440
# The revenues panel scales with the revenues, within these bounds.
_REVENUES_PX = (110, 220)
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

# A value under this share of the largest panel's total is float noise.
_NOISE = 1e-6
# Members and groups under this share of their panel are summed into `Other`.
FOLD_SHARE = 0.005
# A leaf under this share of its panel is drawn without a label: it has no room.
LABEL_SHARE = 0.025
# Revenues under this share of the costs are a note, not a panel.
REVENUE_SHARE = 0.01
# The header band over a group's members, in px.
HEADER_PX = 24


def _fold(
    members: list[tuple[str, float]], total: float
) -> tuple[list[tuple[str, float]], int]:
    """`members` with those under `FOLD_SHARE` of `total` summed as `Other`,
    and how many were summed; a lone small member stays as it is, and so do
    members that are all small (the folded group's own)."""
    small = [(m, v) for m, v in members if v < FOLD_SHARE * total]
    kept = [(m, v) for m, v in members if v >= FOLD_SHARE * total]
    if len(small) < 2 or not kept:  # noqa: PLR2004 one small member gains nothing
        return members, 0
    return [*kept, (FOLDED, sum(v for _, v in small))], len(small)


def _leaf(member: str, value: float, total: float, inner: str) -> dict[str, Any]:
    share = value / total
    leaf: dict[str, Any] = {
        "name": member,
        "value": value,
        "share": share,
        "colorKey": color_key(inner, member),
    }
    if share < LABEL_SHARE:
        leaf["label"] = {"show": False}
    return leaf


def _tree(
    frame: pd.DataFrame,
    outer: str,
    inner: str,
    order: Sequence[str] | None,
) -> tuple[list[dict[str, Any]], int]:
    """The panel's groups with their leaves, small ones folded; and how many
    members were folded away. One group is returned as its bare leaves."""
    total = float(frame["value"].abs().sum())
    groups: dict[str, list[tuple[str, float]]] = {}
    for key, member, v in zip(frame[outer], frame[inner], frame["value"], strict=True):
        groups.setdefault(label(key), []).append((label(member), abs(float(v))))
    sums = {g: sum(v for _, v in ms) for g, ms in groups.items()}
    small = [g for g, v in sums.items() if v < FOLD_SHARE * total]
    if len(small) >= 2 or (small and FOLDED in groups):  # noqa: PLR2004 as `_fold`
        merged = groups.setdefault(FOLDED, [])
        for g in small:
            if g != FOLDED:
                merged.extend(groups.pop(g))
    rank = {name: i for i, name in enumerate(order or [])}
    folded = 0
    out: list[dict[str, Any]] = []
    for name in sorted(groups, key=lambda g: (g == FOLDED, rank.get(g, len(rank)))):
        members, count = _fold(groups[name], total)
        folded += count
        value = sum(v for _, v in members)
        out.append(
            {
                "name": name,
                "value": value,
                "share": value / total,
                "colorKey": color_key(outer, name),
                "children": [_leaf(m, v, total, inner) for m, v in members],
            }
        )
    if len(out) == 1:
        return out[0]["children"], folded
    return out, folded


def _panel(
    data: list[dict[str, Any]], *, name: str, top: int, height: int
) -> dict[str, Any]:
    """One treemap series over `data`; a grouped panel heads each group."""
    grouped = any("children" in item for item in data)
    root = {"upperLabel": {"show": False}, "itemStyle": {"borderWidth": 0}}
    leaves = {"upperLabel": {"show": False}}
    levels = (
        [
            {**root, "itemStyle": {"borderWidth": 0, "gapWidth": 4}},
            {
                "upperLabel": {"show": True, "height": HEADER_PX},
                "itemStyle": {"borderWidth": 2, "gapWidth": 2},
            },
            leaves,
        ]
        if grouped
        else [{**root, "itemStyle": {"borderWidth": 0, "gapWidth": 2}}, leaves]
    )
    return {
        "type": "treemap",
        "name": name,
        "data": data,
        "top": top,
        "height": height,
        "left": 0,
        "right": 0,
        "roam": False,
        "nodeClick": False,
        "breadcrumb": {"show": False},
        "label": {"show": True, "formatter": "{b}"},
        "levels": levels,
    }


def treemap(
    frame: pd.DataFrame,
    outer: str,
    inner: str,
    unit: str | None,
    *,
    order: Sequence[str] | None = None,
) -> Drawn:
    """`value` by (`outer`, `inner`) as a two-level treemap.

    A negative value is a revenue: a treemap has no room for it beside the
    costs, so revenues get a panel of their own below, drawn by magnitude, when
    they reach `REVENUE_SHARE` of the costs (else a note says how much they
    are). Zero, missing and noise values are dropped; members and groups under
    `FOLD_SHARE` of their panel are summed as `Other`. Groups run in `order`
    (unknown ones last). Every item carries `colorKey`, its raw id as `name`,
    and its `share` of the panel; a leaf too small to letter has no label.
    """
    finite = frame[frame["value"].map(lambda v: number(v) not in (None, 0.0))]
    costs = finite[finite["value"] > 0]
    revenues = finite[finite["value"] < 0]
    scale = max(float(costs["value"].sum()), float(-revenues["value"].sum()), 0.0)
    costs = costs[costs["value"] >= _NOISE * scale]
    revenues = revenues[revenues["value"] <= -_NOISE * scale]
    if costs.empty and revenues.empty:
        msg = "every value is zero; nothing to draw"
        raise ChartRenderError(msg)
    notes: list[str] = []
    cost_total = float(costs["value"].sum())
    revenue_total = float(-revenues["value"].sum())
    small_revenues = revenue_total < REVENUE_SHARE * cost_total
    if not costs.empty and not revenues.empty and small_revenues:
        notes.append(
            f"revenues of {format_quantity(revenue_total, unit)} "
            f"({100 * revenue_total / cost_total:.2g} % of the cost) are not drawn"
        )
        revenues = revenues.iloc[0:0]
    panels: list[tuple[str, list[dict[str, Any]], int]] = []
    folded = 0
    for title, part in ((COSTS, costs), (REVENUES, revenues)):
        if part.empty:
            continue
        data, count = _tree(part, outer, inner, order)
        folded += count
        wanted = _COSTS_PX
        if title == REVENUES and panels:
            low, high = _REVENUES_PX
            wanted = round(min(high, max(low, _COSTS_PX * revenue_total / cost_total)))
        panels.append((title, data, wanted))
    if folded:
        notes.append(f"{folded} items under {FOLD_SHARE:.1%} each summed as Other")
    if len(panels) == 1:
        title, data, wanted = panels[0]
        height = clamp_height(wanted + _EDGE_PX)
        option: dict[str, Any] = {
            "tooltip": {"trigger": "item"},
            "series": [
                _panel(data, name=_PANEL_TITLES[title], top=0, height=height - _EDGE_PX)
            ],
        }
        return Drawn(option, height, notes)
    wanted_total = (
        sum(w for _, _, w in panels) + len(panels) * _TITLE_PX + _GAP_PX + _EDGE_PX
    )
    height = clamp_height(wanted_total)
    scale_px = (height - _EDGE_PX - _GAP_PX - len(panels) * _TITLE_PX) / sum(
        w for _, _, w in panels
    )
    titles: list[dict[str, Any]] = []
    series: list[dict[str, Any]] = []
    top = 0
    for index, (title, data, wanted) in enumerate(panels):
        titles.append(
            {
                "id": f"panel-{index}",
                "text": _PANEL_TITLES[title],
                "left": _TITLE_INSET,
                "top": top + _TITLE_INSET // 2,
            }
        )
        top += _TITLE_PX
        panel_height = round(wanted * scale_px)
        series.append(
            _panel(data, name=_PANEL_TITLES[title], top=top, height=panel_height)
        )
        top += panel_height + _GAP_PX
    option = {
        "title": titles,
        "tooltip": {"trigger": "item"},
        "series": series,
    }
    return Drawn(option, height, notes)


__all__ = ["COSTS", "REVENUES", "treemap"]
