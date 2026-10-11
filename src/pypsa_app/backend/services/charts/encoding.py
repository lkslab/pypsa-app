"""Which frame column goes where: the one rule behind every generic chart."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd

from pypsa_app.backend.services.charts.spec import ChartRenderError, Encoding

if TYPE_CHECKING:
    from pypsa_app.backend.services.statistics.query import (
        StatisticsFrame,
        StatisticsQuery,
    )

__all__ = ["MAX_SERIES", "Encoding", "assign_encoding"]

MAX_SERIES = 24

_TIME = ("snapshot", "step")
_STRUCTURAL = ("network", "period", "scenario")
# Ratios and prices do not add up across components.
_INTENSIVE = frozenset({"capacity_factor", "market_value", "prices"})
VALUE = "value"


def assign_encoding(
    frame: StatisticsFrame, query: StatisticsQuery
) -> tuple[pd.DataFrame, Encoding, list[str]]:
    """The frame to draw, its encoding and the notes for dropped columns.

    Each dropped column yields a `"<column>: <value>"` note.

    Categorical and structural columns holding one value are dropped first and
    noted, since they cannot split anything; if that leaves no time column and
    no candidate, the last one dropped stays as x. x is then the time column
    when there is one, else the first candidate; the series are the next
    candidate. Candidates are the categorical columns in frame order, then the
    structural ones. `component` is summed out unless `groupby` is False.
    """
    data = frame.frame
    if data.empty:
        msg = (
            "the statistic is empty for this query; "
            "widen filters or set drop_zero=false"
        )
        raise ChartRenderError(msg)
    data = _collapse_component(data, query)

    columns = [c for c in data.columns if c != VALUE]
    time = [c for c in columns if c in _TIME]
    structural = [c for c in columns if c in _STRUCTURAL]
    categorical = [c for c in columns if c not in _TIME and c not in _STRUCTURAL]
    candidates = categorical + structural

    dropped = [c for c in candidates if (data[c] == data[c].iloc[0]).all()]
    notes = [f"{c}: {data[c].iloc[0]}" for c in dropped]
    candidates = [c for c in candidates if c not in dropped]
    if dropped and not time and not candidates:
        candidates = [dropped.pop()]
        notes.pop()
    data = data.drop(columns=dropped)

    x = time[0] if time else None
    if x is None and candidates:
        x = candidates.pop(0)
    series = candidates.pop(0) if candidates else None
    if candidates:
        msg = (
            f"the statistic has dimensions {', '.join(candidates)} beyond the two "
            "a chart draws; drop them from groupby or filter each down to one value "
            "(a dimension left with one value no longer counts)"
        )
        raise ChartRenderError(msg)
    if series is not None:
        count = len(data[series].unique())
        if count > MAX_SERIES:
            msg = (
                f"{count} series on {series!r} exceed the {MAX_SERIES} a chart "
                f"draws; filter {series} to fewer values"
            )
            raise ChartRenderError(msg)
    return data, Encoding(x=x, series=series, time=x in _TIME), notes


def _collapse_component(data: pd.DataFrame, query: StatisticsQuery) -> pd.DataFrame:
    if "component" not in data.columns:
        return data
    stated = query.groupby
    if stated is False:
        return data
    keys = [c for c in data.columns if c not in ("component", VALUE)]
    if query.metric in _INTENSIVE:
        per_key = (
            data.groupby(keys, sort=False)["component"].nunique() if keys else None
        )
        many = (
            bool((per_key > 1).any())
            if per_key is not None
            else len(data["component"].unique()) > 1
        )
        if many:
            msg = (
                f"{query.metric} cannot be summed across components; "
                "filter components down to one, or set groupby=false"
            )
            raise ChartRenderError(msg)
    if not keys:
        return pd.DataFrame({VALUE: [data[VALUE].sum(min_count=1)]})
    return data.groupby(keys, sort=False, as_index=False, observed=True)[VALUE].sum(
        min_count=1
    )
