"""Which frame column goes where: the one rule behind every generic chart, and
the frame as the table payload.
"""

from __future__ import annotations

import math
import numbers
from typing import TYPE_CHECKING

import pandas as pd

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import MAX_SERIES, Encoding, TableData
from pypsa_app.backend.services.charts.limits import MAX_PANELS
from recordstats import METRICS

if TYPE_CHECKING:
    from recordstats import StatisticsFrame, StatisticsQuery

__all__ = [
    "MAX_SERIES",
    "OTHER",
    "TIME_COLUMNS",
    "VALUE",
    "assign_encoding",
    "check_facet_column",
    "fold_series",
    "table_data",
    "zero_noise",
]

OTHER = "Other"

TIME_COLUMNS = ("snapshot", "step")
_STRUCTURAL = ("network", "period", "scenario")
VALUE = "value"
_NOISE_RELATIVE = 1e-9


def check_facet_column(facet: str | None) -> None:
    """Refuse a facet that is the measured number or a time column."""
    if facet == VALUE:
        msg = f"facet {facet!r} is the measured number, not a dimension to split by"
        raise UnprocessableError(msg)
    if facet in TIME_COLUMNS:
        msg = f"facet {facet!r} is a time column; chart time on x instead"
        raise UnprocessableError(msg)


def assign_encoding(
    frame: StatisticsFrame,
    query: StatisticsQuery,
    *,
    facet: str | None = None,
    fold: int | None = None,
) -> tuple[pd.DataFrame, Encoding, list[str]]:
    """The frame to draw, its encoding and a `<column>: <value>` note per dropped
    column.

    Single-valued categorical and structural columns are dropped, then x is the
    time column or the first candidate and the series the next. A `facet`
    column is set aside first, so the rule applies per panel; it must be a
    dimension of the frame and hold at most `MAX_PANELS` values.
    """
    data = frame.frame
    if data.empty:
        msg = (
            "the statistic is empty for this query; "
            "widen filters or set drop_zero=false"
        )
        raise UnprocessableError(msg)
    data = _collapse_component(data, query)

    columns = [c for c in data.columns if c != VALUE]
    if facet is not None and facet not in columns:
        hint = (
            f"select more {facet}s to facet by it"
            if facet in _STRUCTURAL
            else f"add {facet} to groupby to facet by it"
        )
        msg = (
            f"facet {facet!r} is not a dimension of this statistic, its "
            f"dimensions: {', '.join(columns)}; {hint}"
        )
        raise UnprocessableError(msg)
    if facet is not None:
        panels = data[facet].nunique()
        if panels > MAX_PANELS:
            msg = (
                f"{panels} panels on {facet!r} exceed the {MAX_PANELS} a chart "
                f"draws; filter {facet} to fewer values"
            )
            raise UnprocessableError(msg)
    columns = [c for c in columns if c != facet]
    time = [c for c in columns if c in TIME_COLUMNS]
    structural = [c for c in columns if c in _STRUCTURAL]
    categorical = [c for c in columns if c not in TIME_COLUMNS and c not in _STRUCTURAL]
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
            + ("" if facet else "; or facet by one of them")
        )
        raise UnprocessableError(msg)
    if fold is not None:
        data = _fold_chosen(data, query, fold, series or x, notes)
    if series is not None:
        count = len(data[series].unique())
        if count > MAX_SERIES:
            msg = (
                f"{count} series on {series!r} exceed the {MAX_SERIES} a chart "
                f"draws; filter {series} to fewer values"
            )
            raise UnprocessableError(msg)
    enc = Encoding(x=x, series=series, time=x in TIME_COLUMNS, facet=facet)
    return data, enc, notes


def fold_series(
    frame: pd.DataFrame,
    column: str,
    keep: int,
    *,
    rank_within: str | None = None,
    drop_rest: bool = False,
) -> tuple[pd.DataFrame, str | None]:
    """`frame` with all but the top `keep` values of `column` summed into `Other`.

    Values rank by absolute total over the whole frame, so every facet panel
    keeps the same set. With `rank_within` they rank by their largest absolute
    value inside any one group of that column instead, so a value that is large
    in one member only is kept. With `drop_rest` the rest are dropped, not
    summed. `Other` is drawn last. A no-op when `column` has `keep` values or
    fewer.
    """
    if rank_within is None:
        totals = frame.groupby(column, observed=True)[VALUE].sum().abs()
    else:
        per_group = frame.groupby([column, rank_within], observed=True)[VALUE].sum()
        totals = per_group.abs().groupby(level=column, observed=True).max()
    if len(totals) <= keep:
        return frame, None
    ranked = totals.sort_values(ascending=False, kind="stable")
    kept = set(ranked.index[:keep])
    is_kept = frame[column].isin(kept)
    count = len(totals) - keep
    kept_rows = frame[is_kept]
    if isinstance(kept_rows[column].dtype, pd.CategoricalDtype):
        kept_rows = kept_rows.assign(**{column: kept_rows[column].astype(object)})
    if drop_rest:
        note = f"dropped {count} {column} values beyond the top {keep}"
        return kept_rows.reset_index(drop=True), note
    rest = frame[~is_kept].copy()
    rest[column] = OTHER
    keys = [c for c in frame.columns if c != VALUE]
    other = rest.groupby(keys, sort=False, as_index=False, observed=True, dropna=False)[
        VALUE
    ].sum(min_count=1)
    out = pd.concat([kept_rows, other], ignore_index=True)[list(frame.columns)]
    return out, f"folded {count} {column} values into Other"


def _fold_chosen(
    data: pd.DataFrame,
    query: StatisticsQuery,
    fold: int,
    column: str | None,
    notes: list[str],
) -> pd.DataFrame:
    """Fold `column` (the series, else a categorical x), noting how many."""
    if not METRICS[query.metric].additive:
        msg = (
            f"{query.metric} cannot be folded: its values do not add up; "
            "drop fold, or filter to fewer values"
        )
        raise UnprocessableError(msg)
    if column is None or column in TIME_COLUMNS:
        return data
    data, note = fold_series(data, column, fold)
    if note:
        notes.append(note)
    return data


def _collapse_component(data: pd.DataFrame, query: StatisticsQuery) -> pd.DataFrame:
    if "component" not in data.columns:
        return data
    stated = query.groupby
    if stated is False:
        return data
    keys = [c for c in data.columns if c not in ("component", VALUE)]
    if not METRICS[query.metric].additive:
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
            raise UnprocessableError(msg)
    if not keys:
        return pd.DataFrame({VALUE: [data[VALUE].sum(min_count=1)]})
    return data.groupby(keys, sort=False, as_index=False, observed=True)[VALUE].sum(
        min_count=1
    )


def zero_noise(frame: pd.DataFrame) -> pd.DataFrame:
    """`frame` with values at float-noise level snapped to exactly 0.

    Noise is below `_NOISE_RELATIVE` of the largest magnitude, or below that
    absolute amount when every value is tiny, so a constant attribute that sums
    to rounding error plots as a flat zero line. Noise differs in its last bits
    across platforms, so a payload that kept it would too.
    """
    if frame.empty or VALUE not in frame:
        return frame
    values = pd.to_numeric(frame[VALUE], errors="coerce")
    peak = values.abs().max()
    if pd.isna(peak):
        return frame
    floor = max(peak * _NOISE_RELATIVE, _NOISE_RELATIVE)
    out = frame.copy()
    out[VALUE] = values.mask(values.abs() < floor, 0.0).where(values.notna())
    return out


def table_data(frame: pd.DataFrame, enc: Encoding) -> TableData:
    """`frame` in its own row order as the table payload, with `enc`.

    Timestamps become ISO strings, missing and non-finite numbers `None`,
    anything else its string.
    """
    rows = [[_cell(v) for v in raw] for raw in frame.itertuples(index=False, name=None)]
    return TableData(columns=[str(c) for c in frame.columns], rows=rows, encoding=enc)


def _cell(value: object) -> str | float | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, pd.Timestamp):
        return str(value.isoformat())
    if pd.isna(value):
        return None
    if isinstance(value, numbers.Real) and not isinstance(value, bool):
        return float(value) if math.isfinite(value) else None
    return str(value)
