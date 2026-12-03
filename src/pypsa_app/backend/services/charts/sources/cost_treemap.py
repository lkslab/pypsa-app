"""The `cost_treemap` source: system cost by bus carrier, then carrier.

`system_cost` grouped by `[bus_carrier, carrier]`, exactly as the engine
reports it: bus carriers outside, carriers inside. An empty or missing name is
`unassigned` (as in the sankey). A leaf keeps its sign (a negative value is a
revenue, which the client draws in a panel of its own), and a note carries the
net total when there is one.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Final

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    ChartLint,
    ChartPayload,
    CostTreemapChart,
    TreeData,
    TreeNode,
)
from pypsa_app.backend.services.charts.aggregate import pair_frame
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.lint import tree_lint
from pypsa_app.backend.services.charts.quantity import format_quantity
from pypsa_app.backend.services.charts.titles import default_title

if TYPE_CHECKING:
    import pandas as pd

    from pypsa_app.backend.services.charts.bind import Bound

ROOT = "system_cost"


def _signed(value: object) -> float | None:
    """`value` as a float, None when it is missing, non-finite or zero."""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number != 0 else None


def tree_data(frame: pd.DataFrame, outer: str, inner: str) -> TreeData:
    """`value` by (`outer`, `inner`) as a two-level tree under the cost root.

    Groups and leaves keep the frame's order; zero and non-finite leaves are
    dropped, and a group left without leaves with them. Every value zero is
    refused.
    """
    groups: list[TreeNode] = []
    for key, part in frame.groupby(outer, sort=False):
        leaves = [
            TreeNode(name=str(member), dimension=inner, value=v)
            for member, raw in zip(part[inner], part["value"], strict=True)
            if (v := _signed(raw)) is not None
        ]
        if leaves:
            groups.append(TreeNode(name=str(key), dimension=outer, children=leaves))
    if not groups:
        msg = "every value is zero; nothing to draw"
        raise UnprocessableError(msg)
    return TreeData(root=TreeNode(name=ROOT, dimension="total", children=groups))


class CostTreemapSource:
    """System cost of one network as a tree."""

    name: Final = "cost_treemap"
    binds: Final = "records"

    def render(
        self,
        definition: CostTreemapChart,  # noqa: ARG002
        bound: Bound,
    ) -> ChartPayload:
        """Compute the cost by (bus_carrier, carrier) and return it as the tree."""
        network_ids = list(bound.locals)
        records = list(bound.locals.values())
        frame, unit = pair_frame(
            "system_cost", ("bus_carrier", "carrier"), records, network_ids
        )
        data = tree_data(frame, "bus_carrier", "carrier")
        notes: list[str] = []
        if (frame["value"] < 0).any():
            notes.append(
                f"net system cost {format_quantity(frame['value'].sum(), unit)}"
                ": costs minus the revenues panel"
            )
        names = {str(v) for col in ("bus_carrier", "carrier") for v in frame[col]}
        return ChartPayload(
            data=data,
            unit=unit,
            notes=notes,
            carriers=carrier_styles(records, names),
        )

    def title(self, definition: CostTreemapChart) -> str:
        """The generic subject and form title."""
        return default_title(definition)

    def lint(self, definition: CostTreemapChart, payload: ChartPayload) -> ChartLint:  # noqa: ARG002
        """What the payload draws, counted as its kind."""
        return tree_lint(payload)

    def check(self, definition: CostTreemapChart) -> None:
        """No rule beyond the variant's own."""


SOURCE = CostTreemapSource()
