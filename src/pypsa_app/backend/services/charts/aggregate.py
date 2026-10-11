"""One statistics query over one network, collapsed onto two grouping columns."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from agent_contract.statistics import StatisticsFilters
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

UNASSIGNED = "unassigned"
"""The name of a dimension value the network leaves empty.

An empty string and a missing value (NaN, None) are the same thing in a
grouping column, so both come out of `pair_frame` as this one label.
"""


def _named(value: object) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return UNASSIGNED
    return str(value) or UNASSIGNED


def pair_frame(  # noqa: PLR0913 one query's knobs, all keyword-only past the keys
    metric: Metric,
    keys: tuple[str, str],
    records: Sequence[Path],
    network_ids: Sequence[str],
    *,
    window: SnapshotWindow | None = None,
    time_sum: bool = False,
    components: Sequence[str] | None = None,
    allow_empty: bool = False,
) -> tuple[pd.DataFrame, str | None]:
    """`metric` grouped by `keys`, summed over time and components.

    Returns `[keys[0], keys[1], value]` and the unit. The values are the
    engine's own; the only arithmetic here is summing the component rows the
    engine reports per group. A network with several periods or scenarios is
    refused, since summing across them would not be a flow or a cost.

    Empty and missing values of either key become `UNASSIGNED`. `components`
    restricts the query to those components; an empty result is refused
    unless `allow_empty`, which returns the empty frame.
    """
    (network_id,) = network_ids  # the registry already refuses several
    (record,) = records
    query = StatisticsQuery(
        metric=metric,
        networks=[network_id],
        groupby=list(keys),
        groupby_time="sum" if time_sum else None,
        window=window,
        filters=StatisticsFilters(
            components=None if components is None else list(components)
        ),
    )
    result = compute_statistics(query, [record])
    data = result.frame
    if len(data) > MAX_ROWS:
        raise StatisticsResultTooLargeError(len(data), MAX_ROWS)
    if data.empty and allow_empty:
        return data[[*keys, "value"]], result.unit
    if data.empty:
        msg = "the statistic is empty for this network; nothing to draw"
        raise ChartRenderError(msg)
    for column in _STRUCTURAL:
        if column in data.columns and (data[column] != data[column].iloc[0]).any():
            msg = (
                f"the network has several {column}s; this chart draws one "
                f"total, so use a recipe that keeps {column} as a dimension"
            )
            raise ChartRenderError(msg)
    data = data.assign(**{key: data[key].map(_named) for key in keys})
    pair = data.groupby(list(keys), sort=False)["value"].sum()
    return pair.reset_index(), result.unit
