"""One statistics query over one network, collapsed onto two grouping columns."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.statistics.engine import compute_statistics
from pypsa_app.backend.services.statistics.query import StatisticsQuery
from pypsa_app.backend.services.statistics.service import (
    MAX_ROWS,
    StatisticsResultTooLargeError,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pandas as pd

    from agent_contract.statistics import Metric, SnapshotWindow

_STRUCTURAL = ("period", "scenario")


def pair_frame(
    metric: Metric,
    keys: tuple[str, str],
    records: Sequence[Path],
    network_ids: Sequence[str],
    *,
    window: SnapshotWindow | None = None,
    time_sum: bool = False,
) -> tuple[pd.DataFrame, str | None]:
    """`metric` grouped by `keys`, summed over time and components.

    Returns `[keys[0], keys[1], value]` and the unit. The values are the
    engine's own; the only arithmetic here is summing the component rows the
    engine reports per group. A network with several periods or scenarios is
    refused, since summing across them would not be a flow or a cost.
    """
    query = StatisticsQuery(
        metric=metric,
        networks=list(network_ids[:1]),
        groupby=list(keys),
        groupby_time="sum" if time_sum else None,
        window=window,
    )
    result = compute_statistics(query, records[:1])
    data = result.frame
    if len(data) > MAX_ROWS:
        raise StatisticsResultTooLargeError(len(data), MAX_ROWS)
    for column in _STRUCTURAL:
        if column in data.columns and (data[column] != data[column].iloc[0]).any():
            msg = (
                f"the network has several {column}s; this chart draws one "
                f"total, so use a recipe that keeps {column} as a dimension"
            )
            raise ChartRenderError(msg)
    if data.empty:
        msg = "the statistic is empty for this network; nothing to draw"
        raise ChartRenderError(msg)
    pair = data.groupby(list(keys), sort=False, dropna=False)["value"].sum()
    return pair.reset_index(), result.unit
