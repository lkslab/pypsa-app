"""One statistics query over one network, collapsed onto two grouping columns."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd

from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.statistics.service import (
    MAX_ROWS,
    StatisticsResultTooLargeError,
)
from recordstats.engine import compute_statistics
from recordstats.query import StatisticsQuery
from recordstats.vocabulary import StatisticsFilters

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from recordstats.vocabulary import Metric, SnapshotWindow

_STRUCTURAL = ("period", "scenario")

UNASSIGNED = "unassigned"
"""The name of a dimension value the network leaves empty.

An empty string and a missing value (NaN, None) are the same thing in a
grouping column, so both come out of `pair_frame` as this one label.
"""


def _named(value: object) -> str:
    if pd.isna(value):
        return UNASSIGNED
    return str(value) or UNASSIGNED


def pair_frame(  # noqa: PLR0913 one query's knobs, all keyword-only past the keys
    metric: Metric,
    keys: tuple[str, ...],
    records: Sequence[Path],
    network_ids: Sequence[str],
    *,
    window: SnapshotWindow | None = None,
    time_sum: bool = False,
    components: Sequence[str] | None = None,
    bus_carrier: str | None = None,
    allow_empty: bool = False,
) -> tuple[pd.DataFrame, str | None]:
    """`[*keys, value]` and the unit of `metric`, summed over time and components.

    `components` and `bus_carrier` filter what is counted. Several periods or
    scenarios are refused unless the column is one of `keys` (a source that
    draws one panel per period asks for it), and an empty result unless
    `allow_empty`.
    """
    (network_id,) = network_ids  # the registry already refuses several
    (record,) = records
    # The engine adds `period` and `scenario` to every row of a record that
    # has them; they are not groupers to ask for.
    query = StatisticsQuery(
        metric=metric,
        networks=[network_id],
        groupby=[k for k in keys if k not in _STRUCTURAL],
        groupby_time="sum" if time_sum else None,
        window=window,
        filters=StatisticsFilters(
            components=None if components is None else list(components),
            bus_carrier=bus_carrier,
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
        if column in keys:
            continue
        if column in data.columns and (data[column] != data[column].iloc[0]).any():
            msg = (
                f"the network has several {column}s; this chart draws one "
                f"total, so use a source that keeps {column} as a dimension"
            )
            raise ChartRenderError(msg)
    data = data.assign(**{key: data[key].map(_named) for key in keys})
    pair = data.groupby(list(keys), sort=False)["value"].sum()
    return pair.reset_index(), result.unit
