"""Which frame column goes where: the one rule behind every generic chart."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd

from pypsa_app.backend.schemas.charts import MAX_SERIES, Encoding
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from recordstats.query import StatisticsFrame, StatisticsQuery

__all__ = ["FOLDED", "MAX_SERIES", "assign_encoding"]

# The series the smaller ones fold into; coloured as the Other sector.
FOLDED = "Other"
# Relative floor under which a series is float noise, not a series.
NOISE = 1e-9

TIME_COLUMNS = ("snapshot", "step")
_STRUCTURAL = ("network", "period", "scenario")
# Ratios and prices do not add up across components.
_INTENSIVE = frozenset({"capacity_factor", "market_value", "prices"})
VALUE = "value"


def assign_encoding(
    frame: StatisticsFrame,
    query: StatisticsQuery,
    *,
    facet: str | None = None,
    fold: int | None = None,
    stacked: bool = False,
) -> tuple[pd.DataFrame, Encoding, list[str]]:
    """The frame to draw, its encoding and a `<column>: <value>` note per dropped
    column.

    Single-valued categorical and structural columns are dropped, then x is the
    time column or the first candidate and the series the next. A `facet`
    column is set aside first, so the rule applies per panel. With `fold`, the
    series beyond the `fold` largest are summed into one `FOLDED` series.

    A `stacked` form stacks its series, and a stack of networks, scenarios or
    periods adds up nothing: with such a structural column among the
    candidates it takes x, so each network (scenario, period) is one bar whose
    stack is the categorical split, and the bars compare.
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
        raise ChartRenderError(msg)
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
    if x is None and stacked:
        on_x = next((c for c in candidates if c in _STRUCTURAL), None)
        if on_x is not None:
            candidates.remove(on_x)
            x = on_x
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
        raise ChartRenderError(msg)
    if series is not None and fold is not None:
        data, folded, noise = _fold(data, series, fold, facet=facet)
        if noise:
            notes.append(f"{series}: {noise} series left out, float noise")
        if folded:
            notes.append(f"{series}: {folded} smaller series summed as {FOLDED}")
    if series is not None:
        count = len(data[series].unique())
        if count > MAX_SERIES:
            msg = (
                f"{count} series on {series!r} exceed the {MAX_SERIES} a chart "
                f"draws; filter {series} to fewer values"
            )
            raise ChartRenderError(msg)
    enc = Encoding(x=x, series=series, time=x in TIME_COLUMNS, facet=facet)
    return data, enc, notes


def _fold(
    data: pd.DataFrame, series: str, keep: int, *, facet: str | None = None
) -> tuple[pd.DataFrame, int, int]:
    """`data` with every series beyond the `keep` largest summed into one
    `FOLDED` series appended last; how many were folded; and how many were
    left out first as float noise.

    A series' size is the sum of its magnitudes over the whole frame, so
    facet panels agree on one legend; with a `facet` it is the largest share
    the series takes of any one panel, so a panel of small flows keeps its
    own main series beside a panel of large ones. A series whose largest
    magnitude in a panel is under `NOISE` of the frame's largest is solver
    residue there (a balance that nets to 1e-8), not a series: those rows go
    before the fold rather than being drawn or summed into `FOLDED`, whatever
    their share of the panel (a panel of residue alone would give them the
    whole share, and a carrier real in one panel may be residue in another).
    A series left with no rows counts as left out.
    """
    magnitude = data[VALUE].abs()
    keys = [data[facet], data[series]] if facet is not None else [data[series]]
    peak = magnitude.groupby(keys, sort=False, observed=True).transform("max")
    quiet = peak < NOISE * magnitude.max()
    noise: set[object] = set()
    if quiet.any():
        before = set(data[series].astype(object))
        data = data[~quiet]
        noise = before - set(data[series].astype(object))
    size = _series_size(data, series, facet)
    if len(size) <= keep:
        return data, 0, len(noise)
    kept = set(size.sort_values(ascending=False).index[:keep])
    names = data[series].astype(object)
    top = data[names.isin(kept)].copy()
    rest = data[~names.isin(kept)]
    keys = [c for c in data.columns if c not in (series, VALUE)]
    others = (
        rest.groupby(keys, sort=False, as_index=False, observed=True)[VALUE].sum(
            min_count=1
        )
        if keys
        else pd.DataFrame({VALUE: [rest[VALUE].sum(min_count=1)]})
    )
    others[series] = FOLDED
    top[series] = top[series].astype(object)
    folded = pd.concat([top, others[list(data.columns)]], ignore_index=True)
    return folded, len(size) - keep, len(noise)


def _series_size(data: pd.DataFrame, series: str, facet: str | None) -> pd.Series:
    magnitude = data[VALUE].abs()
    if facet is None:
        return magnitude.groupby(data[series], sort=False, observed=True).sum()
    per_panel = magnitude.groupby(
        [data[facet], data[series]], sort=False, observed=True
    ).sum()
    panel_total = per_panel.groupby(level=0, sort=False, observed=True).transform("sum")
    share = per_panel / panel_total.where(panel_total > 0, 1.0)
    return share.groupby(level=1, sort=False, observed=True).max()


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
